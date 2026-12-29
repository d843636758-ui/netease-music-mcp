#!/usr/bin/env python3
"""NetEase Cloud Music MCP Server - Pure Python, zero dependencies.

A lightweight MCP server that connects AI assistants to NetEase Cloud Music
for playlist management, music discovery, and listening history analysis.

GitHub: https://github.com/d843636758-ui/netease-music-mcp
License: MIT
"""
import hmac
import http.server
import json
import logging
import os
import pathlib
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
import uuid
from http.server import HTTPServer

# --- Configuration ---
MUSIC_U = os.environ.get("MUSIC_U", "")
NETEASE_COOKIE = os.environ.get("NETEASE_COOKIE", "") or (f"MUSIC_U={MUSIC_U}" if MUSIC_U else "")
NETEASE_CSRF = os.environ.get("NETEASE_CSRF", "")
MCP_ACCESS_TOKEN = os.environ.get("MCP_ACCESS_TOKEN", "") or os.environ.get("PASSWORD", "")
PORT = int(os.environ.get("MCP_PORT", os.environ.get("PORT", "3456")))
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
SESSION_ID = str(uuid.uuid4())
VERSION = "4.1.0"
PROTOCOL_VERSION = "2025-03-26"
MUSIC_CARD_URI = "ui://netease/music-card-v1.html"
MAX_REQUEST_BYTES = 1024 * 1024
UI_PATH = pathlib.Path(__file__).with_name("ui") / "music-card.html"
PLAYBACK_STATE_LOCK = threading.Lock()
PLAYBACK_STATE = {"song_id": None, "first_seen_ms": None, "last_seen_ms": None}

logging.basicConfig(level=getattr(logging, LOG_LEVEL, logging.INFO),
                    format='%(asctime)s [%(levelname)s] %(message)s')
logger = logging.getLogger("mcp-netease")

SERVER_INSTRUCTIONS = (
    "This server manages one private NetEase Cloud Music account. Use read tools freely. "
    "Before any write tool, verify the target playlist/song ID from a read tool and obtain "
    "clear user intent. Removing songs, unliking songs, and reordering playlists are destructive. "
    "Never expose cookies, CSRF values, or access tokens in responses."
)

# --- CSRF Helper ---
def get_csrf():
    if NETEASE_CSRF:
        return NETEASE_CSRF
    for part in NETEASE_COOKIE.split(';'):
        part = part.strip()
        if part.startswith('__csrf='):
            return part.split('=', 1)[1]
    return ''

# --- NetEase API Helper ---
def netease_request(path, data=None, method='POST'):
    """Make authenticated request to NetEase Cloud Music API."""
    url = f'https://music.163.com{path}'
    headers = {
        'Cookie': NETEASE_COOKIE,
        'Content-Type': 'application/x-www-form-urlencoded',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Referer': 'https://music.163.com/',
    }
    if data:
        body = urllib.parse.urlencode(data).encode()
    else:
        body = None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            logger.error("NetEase HTTP error [%s]: status=%s", path, exc.code)
            return {"code": exc.code, "error": "NetEase request failed"}
        except Exception as exc:
            if attempt < 3:
                logger.warning("NetEase request retry %s/3 [%s]: %s", attempt, path, type(exc).__name__)
                time.sleep(0.25 * (2 ** (attempt - 1)))
                continue
            logger.error("NetEase request failed after 3 attempts [%s]: %s", path, type(exc).__name__)
            return {"code": -1, "error": "NetEase request failed"}


def song_summary(song):
    """Normalize the different song shapes returned by NetEase APIs."""
    artists_raw = song.get('ar') or song.get('artists') or []
    album_raw = song.get('al') or song.get('album') or {}
    artists = [a.get('name', '?') for a in artists_raw if isinstance(a, dict)]
    song_id = song.get('id')
    cover_url = album_raw.get('picUrl') or album_raw.get('blurPicUrl')
    duration_ms = song.get('dt') or song.get('duration') or 0
    return {
        "id": song_id,
        "title": song.get('name', '?'),
        "artists": artists,
        "artist": ', '.join(artists),
        "album": album_raw.get('name'),
        "cover_url": cover_url,
        "duration_ms": duration_ms,
        "link": f"https://music.163.com/#/song?id={song_id}" if song_id else None,
    }

# --- Tool Implementations ---

def search_song(params):
    """Search songs by keyword."""
    query = params.get('query', '')
    limit = min(int(params.get('limit', 5)), 10)
    result = netease_request(f'/api/search/get?s={urllib.parse.quote(query)}&type=1&limit={limit}&offset=0', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Search failed", "detail": result}
    songs = result.get('result', {}).get('songs', [])
    output = [song_summary(song) for song in songs]
    legacy_results = [f"{i}. {song['title']} - {song['artist']} (ID:{song['id']})" for i, song in enumerate(output, 1)]
    return {"query": query, "count": len(output), "songs": output, "results": legacy_results}

def play_music(params):
    """Search and format a song for playback."""
    query = params.get('query', '')
    result = netease_request(f'/api/search/get?s={urllib.parse.quote(query)}&type=1&limit=1&offset=0', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Search failed"}
    songs = result.get('result', {}).get('songs', [])
    if not songs:
        return {"error": "No songs found"}
    top_match = songs[0]
    song_id = top_match.get('id')
    if song_id:
        details = netease_request('/api/v3/song/detail', data={'c': json.dumps([{"id": int(song_id)}])})
        detail_songs = details.get('songs', []) if isinstance(details, dict) and details.get('code') == 200 else []
        if detail_songs:
            top_match = detail_songs[0]
    song = song_summary(top_match)
    song["query"] = query
    return song

def get_play_history(params):
    """Get play history (weekly or all-time)."""
    all_time = str(params.get('all_time', 'false')).lower() == 'true'
    limit = int(params.get('limit', 30))
    rec_type = 0 if all_time else 1
    result = netease_request(f'/api/v1/play/record?type={rec_type}&limit={limit}', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to get play history", "detail": result}
    key = 'allData' if all_time else 'weekData'
    records = result.get(key, [])[:limit]
    output = []
    for i, r in enumerate(records, 1):
        song = r.get('song', {})
        artists = ', '.join(a['name'] for a in song.get('ar', []))
        score = r.get('score', 0)
        output.append(f"{i}. {song.get('name', '?')} - {artists} (plays: {score}, ID:{song.get('id')})")
    return {"history": output}

def _play_event_diagnostic():
    """Diagnose empty play events without exposing cookies or account identifiers."""
    account = netease_request('/api/w/nuser/account/get', method='GET')
    if not isinstance(account, dict) or account.get('code') != 200 or not (account.get('account') or {}).get('id'):
        return {
            "account_status": "unverified",
            "hint": "The NetEase session may have expired, or its account endpoint changed. Refresh NETEASE_COOKIE on the server and check upstream logs.",
        }
    return {
        "account_status": "verified",
        "hint": "The account is readable, but NetEase returned no recent play events. This API does not expose the iOS player's live state.",
    }


def get_recent_plays(params):
    """Get actual recent play events with timestamps."""
    limit = min(int(params.get('limit', 100)), 300)
    result = netease_request(f'/api/play-record/song/list?limit={limit}', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to get recent plays", "detail": result}
    records = result.get('data', {}).get('list', [])
    output = []
    for i, r in enumerate(records, 1):
        song = r.get('data', {})
        artists = ', '.join(a['name'] for a in song.get('ar', []))
        play_time = r.get('time', 0)
        time_str = time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(play_time / 1000)) if play_time else '?'
        output.append(f"{i}. {song.get('name', '?')} - {artists} (ID:{song.get('id')}) [{time_str}]")
    if not output:
        return {"recent_plays": [], **_play_event_diagnostic()}
    return {"recent_plays": output}


def _format_clock(milliseconds):
    total = max(0, int(milliseconds or 0) // 1000)
    return f"{total // 60}:{total % 60:02d}"


def _parse_lrc(raw_lyrics):
    """Parse common LRC timestamps into an ordered list of lyric lines."""
    entries = []
    for raw_line in (raw_lyrics or '').splitlines():
        line = raw_line.strip()
        cursor = 0
        timestamps = []
        while cursor < len(line) and line[cursor] == '[':
            end = line.find(']', cursor)
            if end < 0:
                break
            stamp = line[cursor + 1:end]
            try:
                parts = stamp.split(':')
                if len(parts) == 2:
                    minute, second = parts
                    milliseconds = int((int(minute) * 60 + float(second)) * 1000)
                elif len(parts) == 3:
                    # Some NetEase lyrics use [mm:ss:cc], where cc is
                    # centiseconds, instead of the usual [mm:ss.cc].
                    minute, second, centisecond = parts
                    milliseconds = (
                        (int(minute) * 60 + int(second)) * 1000
                        + int(centisecond.ljust(2, '0')[:2]) * 10
                    )
                else:
                    raise ValueError("unsupported LRC timestamp")
                timestamps.append(milliseconds)
            except (ValueError, TypeError):
                pass
            cursor = end + 1
        text = line[cursor:].strip()
        if text:
            entries.extend({"time_ms": stamp, "text": text} for stamp in timestamps)
    return sorted(entries, key=lambda item: item["time_ms"])


def _lyric_window(entries, position_ms):
    if not entries:
        return {"current": None, "previous": None, "next": None}
    current_index = -1
    for index, entry in enumerate(entries):
        if entry["time_ms"] > position_ms:
            break
        current_index = index
    if current_index < 0:
        return {"current": None, "previous": None, "next": entries[0]}
    return {
        "current": entries[current_index],
        "previous": entries[current_index - 1] if current_index > 0 else None,
        "next": entries[current_index + 1] if current_index + 1 < len(entries) else None,
    }


def _event_timestamp_ms(record):
    """Read timestamp variants seen across NetEase mobile/web responses."""
    candidates = (
        "time", "playTime", "play_time", "eventTime", "event_time",
        "timestamp", "createTime", "updateTime",
    )
    containers = [record]
    for key in ("resourceExtInfo", "extInfo", "playInfo", "meta"):
        value = record.get(key) if isinstance(record, dict) else None
        if isinstance(value, dict):
            containers.append(value)
    for container in containers:
        for key in candidates:
            value = container.get(key)
            try:
                numeric = int(value)
            except (TypeError, ValueError):
                continue
            if numeric <= 0:
                continue
            # Normalize Unix seconds to milliseconds; reject implausible dates.
            if numeric < 10_000_000_000:
                numeric *= 1000
            if 1_500_000_000_000 <= numeric <= int(time.time() * 1000) + 86_400_000:
                return numeric, key
    return None, None


def _observation_timestamp_ms(song_id, now_ms):
    """Advance a low-confidence playhead when NetEase omits event timestamps."""
    with PLAYBACK_STATE_LOCK:
        if PLAYBACK_STATE["song_id"] != song_id:
            PLAYBACK_STATE.update({
                "song_id": song_id,
                "first_seen_ms": now_ms,
                "last_seen_ms": now_ms,
            })
        else:
            PLAYBACK_STATE["last_seen_ms"] = now_ms
        return PLAYBACK_STATE["first_seen_ms"]


def get_current_playback(params):
    """Estimate current playback and lyric position from the newest mobile play event."""
    result = netease_request('/api/play-record/song/list?limit=1', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to get current playback", "detail": result}
    records = result.get('data', {}).get('list', [])
    if not records:
        diagnostic = _play_event_diagnostic()
        return {
            "status": "unavailable" if diagnostic["account_status"] != "verified" else "unknown",
            "reason": "No recent play events were returned.",
            **diagnostic,
        }

    record = records[0]
    song = record.get('data', {})
    summary = song_summary(song)
    now_ms = int(time.time() * 1000)
    observed_at_ms, timestamp_source = _event_timestamp_ms(record)
    if not observed_at_ms:
        observed_at_ms = _observation_timestamp_ms(summary.get('id'), now_ms)
        timestamp_source = "server_first_seen"
    event_age_ms = max(0, now_ms - observed_at_ms) if observed_at_ms else 0
    duration_ms = int(summary.get('duration_ms') or 0)
    position_ms = min(event_age_ms, duration_ms) if duration_ms else event_age_ms
    likely_playing = bool(observed_at_ms and duration_ms and event_age_ms <= duration_ms + 10000)

    if timestamp_source == "server_first_seen":
        confidence = "low"
    elif event_age_ms <= 90000:
        confidence = "medium"
    elif likely_playing:
        confidence = "low"
    else:
        confidence = "stale"

    lyrics = {"current": None, "previous": None, "next": None}
    if params.get('include_lyrics', True) and summary.get('id'):
        lyric_result = netease_request(
            f"/api/song/lyric?id={summary['id']}&lv=1&tv=1", method='GET'
        )
        if lyric_result and lyric_result.get('code') == 200:
            lyrics = _lyric_window(
                _parse_lrc(lyric_result.get('lrc', {}).get('lyric', '')),
                position_ms,
            )

    return {
        "status": "likely_playing" if likely_playing else "last_seen",
        "song": summary,
        "position": {
            "estimated": True,
            "position_ms": position_ms,
            "duration_ms": duration_ms,
            "display": f"{_format_clock(position_ms)} / {_format_clock(duration_ms)}" if duration_ms else _format_clock(position_ms),
            "progress_percent": round(position_ms * 100 / duration_ms, 1) if duration_ms else None,
            "confidence": confidence,
        },
        "lyrics_at_position": lyrics,
        "observed_at_ms": observed_at_ms or None,
        "event_age_ms": event_age_ms if observed_at_ms else None,
        "timestamp_source": timestamp_source,
        "source": "netease_recent_play_event_estimate" if timestamp_source != "server_first_seen" else "server_observation_estimate",
        "limitation": "The NetEase mobile app does not expose its live playhead. When its event timestamp is absent, progress starts when this server first observes the song and remains a low-confidence estimate.",
    }

def daily_recommend(params):
    """Get daily personalized recommendations."""
    result = netease_request('/api/v3/discovery/recommend/songs', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to get recommendations", "detail": result}
    songs = result.get('data', {}).get('dailySongs', [])
    output = []
    for i, s in enumerate(songs, 1):
        artists = ', '.join(a['name'] for a in s.get('ar', []))
        output.append(f"{i}. {s['name']} - {artists} (ID:{s['id']})")
    return {"recommendations": output}

def list_my_playlists(params):
    """List all playlists of the logged-in user."""
    uid_result = netease_request('/api/w/nuser/account/get', method='GET')
    if not uid_result or uid_result.get('code') != 200:
        return {"error": "Failed to get user info"}
    uid = uid_result.get('account', {}).get('id')
    if not uid:
        return {"error": "Cannot determine user ID"}
    result = netease_request(f'/api/user/playlist?uid={uid}&limit=50&offset=0', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to get playlists"}
    playlists = result.get('playlist', [])
    output = []
    for p in playlists:
        owner = "mine" if p.get('creator', {}).get('userId') == uid else "collected"
        desc = f" | {p.get('description', '')[:30]}" if p.get('description') else ""
        output.append(f"ID:{p['id']} | {p['name']} | {p.get('trackCount', 0)} songs ({owner}){desc}")
    return {"playlists": output}

def get_playlist_songs(params):
    """Get all songs in a playlist."""
    pid = params.get('playlist_id')
    if not pid:
        return {"error": "playlist_id required"}
    result = netease_request(f'/api/v6/playlist/detail?id={pid}', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to get playlist", "detail": result}
    playlist = result.get('playlist', {})
    tracks = playlist.get('tracks', [])
    output = []
    for i, t in enumerate(tracks, 1):
        artists = ', '.join(a['name'] for a in t.get('ar', []))
        output.append(f"{i}. {t['name']} - {artists} (ID:{t['id']})")
    return {"name": playlist.get('name'), "songs": output}

def create_playlist(params):
    """Create a new playlist."""
    name = params.get('name', 'New Playlist')
    privacy = params.get('privacy', 0)
    desc = params.get('description', '')
    csrf = get_csrf()
    data = {'name': name, 'privacy': privacy, 'csrf_token': csrf}
    result = netease_request(f'/api/playlist/create?csrf_token={csrf}', data)
    if not result or result.get('code') != 200:
        return {"error": "Failed to create playlist", "detail": result}
    pid = result.get('id') or result.get('playlist', {}).get('id')
    # Set description if provided
    desc_status = ""
    if desc and pid:
        desc_data = {'id': pid, 'desc': desc, 'csrf_token': csrf}
        desc_result = netease_request(f'/api/playlist/desc/update?csrf_token={csrf}', desc_data)
        if desc_result and desc_result.get('code') == 200:
            desc_status = f" | Description: set"
        else:
            desc_status = f" | Description: failed"
    return {"playlist_id": pid, "name": name, "status": f"created{desc_status}"}

def add_to_playlist(params):
    """Add songs to a playlist."""
    pid = params.get('playlist_id')
    song_ids = params.get('song_ids', '')
    if not pid or not song_ids:
        return {"error": "playlist_id and song_ids required"}
    csrf = get_csrf()
    ids = [s.strip() for s in str(song_ids).split(',')]
    data = {'pid': pid, 'trackIds': json.dumps(ids), 'op': 'add', 'csrf_token': csrf}
    result = netease_request(f'/api/playlist/manipulate/tracks?csrf_token={csrf}', data)
    if not result or result.get('code') != 200:
        return {"error": "Failed to add songs", "detail": result}
    return {"status": f"Added {len(ids)} song(s) to playlist {pid}"}

def remove_from_playlist(params):
    """Remove songs from a playlist."""
    pid = params.get('playlist_id')
    song_ids = params.get('song_ids', '')
    if not pid or not song_ids:
        return {"error": "playlist_id and song_ids required"}
    csrf = get_csrf()
    ids = [s.strip() for s in str(song_ids).split(',')]
    data = {'pid': pid, 'trackIds': json.dumps(ids), 'op': 'del', 'csrf_token': csrf}
    result = netease_request(f'/api/playlist/manipulate/tracks?csrf_token={csrf}', data)
    if not result or result.get('code') != 200:
        return {"error": "Failed to remove songs", "detail": result}
    return {"status": f"Removed {len(ids)} song(s) from playlist {pid}"}

def like_song(params):
    """Like or unlike a song."""
    song_id = params.get('song_id')
    like = str(params.get('like', 'true')).lower() == 'true'
    if not song_id:
        return {"error": "song_id required"}
    csrf = get_csrf()
    result = netease_request(f'/api/song/like?trackId={song_id}&like={str(like).lower()}&csrf_token={csrf}', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to like/unlike song", "detail": result}
    action = "Liked" if like else "Unliked"
    return {"status": f"{action} song {song_id}"}

def update_playlist_description(params):
    """Update a playlist's description."""
    pid = params.get('playlist_id')
    desc = params.get('description', '')
    if not pid:
        return {"error": "playlist_id required"}
    csrf = get_csrf()
    data = {'id': pid, 'desc': desc, 'csrf_token': csrf}
    result = netease_request(f'/api/playlist/desc/update?csrf_token={csrf}', data)
    if not result or result.get('code') != 200:
        return {"error": "Failed to update description", "detail": result}
    return {"status": f"Updated description for playlist {pid}"}

def reorder_playlist_tracks(params):
    """Reorder all tracks in a playlist."""
    pid = params.get('playlist_id')
    song_ids = params.get('song_ids', '')
    if not pid or not song_ids:
        return {"error": "playlist_id and song_ids required"}
    csrf = get_csrf()
    ids = [int(s.strip()) for s in str(song_ids).split(',')]
    # Get current order
    detail = netease_request(f'/api/v6/playlist/detail?id={pid}', method='GET')
    if not detail or detail.get('code') != 200:
        return {"error": "Failed to get playlist detail"}
    current_ids = [t['id'] for t in detail.get('playlist', {}).get('tracks', [])]
    if current_ids == ids:
        return {"status": "Playlist is already in the requested order."}
    data = {'pid': pid, 'trackIds': json.dumps(ids), 'op': 'update', 'csrf_token': csrf}
    result = netease_request(f'/api/playlist/manipulate/tracks?csrf_token={csrf}', data)
    if not result or result.get('code') != 200:
        return {"error": "Failed to reorder", "detail": result}
    return {"status": f"Reordered {len(ids)} tracks in playlist {pid}"}

def get_song_lyrics(params):
    """Get lyrics for a song."""
    song_id = params.get('song_id')
    if not song_id:
        return {"error": "song_id required"}
    result = netease_request(f'/api/song/lyric?id={song_id}&lv=1&tv=1', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to get lyrics", "detail": result}
    lrc = result.get('lrc', {}).get('lyric', '')
    tlyric = result.get('tlyric', {}).get('lyric', '')
    return {"lyrics": lrc, "translation": tlyric if tlyric else None, "song_id": song_id}

def get_song_details(params):
    """Get detailed info for one or more songs (max 50)."""
    song_ids = params.get('song_ids', '')
    if not song_ids:
        return {"error": "song_ids required (comma-separated)"}
    ids = [s.strip() for s in str(song_ids).split(',')][:50]
    c_param = json.dumps([{"id": int(i)} for i in ids])
    result = netease_request(f'/api/v3/song/detail', data={'c': c_param})
    if not result or result.get('code') != 200:
        return {"error": "Failed to get song details", "detail": result}
    songs = result.get('songs', [])
    output = []
    for s in songs:
        artists = ', '.join(a['name'] for a in s.get('ar', []))
        album = s.get('al', {}).get('name', '?')
        duration_ms = s.get('dt', 0)
        duration_str = f"{duration_ms // 60000}:{(duration_ms % 60000) // 1000:02d}"
        publish_time = s.get('publishTime', 0)
        year = time.strftime('%Y', time.gmtime(publish_time / 1000)) if publish_time else '?'
        output.append({"id": s['id'], "name": s['name'], "artists": artists,
                       "album": album, "duration": duration_str, "year": year})
    return {"songs": output}

def get_artist_hot_songs(params):
    """Get an artist's top/hot songs."""
    artist_id = params.get('artist_id')
    if not artist_id:
        return {"error": "artist_id required"}
    result = netease_request(f'/api/artist/top/song?id={artist_id}&limit=20', method='GET')
    if not result or result.get('code') != 200:
        # Fallback to older API
        result = netease_request(f'/api/v1/artist/{artist_id}', method='GET')
        if not result or result.get('code') != 200:
            return {"error": "Failed to get artist songs", "detail": result}
        songs = result.get('hotSongs', [])
    else:
        songs = result.get('songs', [])
    output = []
    for i, s in enumerate(songs[:20], 1):
        artists = ', '.join(a['name'] for a in s.get('ar', s.get('artists', [])))
        output.append(f"{i}. {s['name']} - {artists} (ID:{s['id']})")
    artist_name = songs[0].get('ar', songs[0].get('artists', [{}]))[0].get('name', '?') if songs else '?'
    return {"artist": artist_name, "hot_songs": output}

def get_personal_fm(params):
    """Get personal FM recommendations."""
    result = netease_request('/api/v1/radio/get', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to get personal FM", "detail": result}
    songs = result.get('data', [])
    output = []
    for i, s in enumerate(songs, 1):
        artists = ', '.join(a['name'] for a in s.get('artists', []))
        album = s.get('album', {}).get('name', '?')
        output.append(f"{i}. {s['name']} - {artists} | Album: {album} (ID:{s['id']})")
    return {"personal_fm": output}

def get_liked_songs(params):
    """Get all liked (hearted) song IDs."""
    uid_result = netease_request('/api/w/nuser/account/get', method='GET')
    if not uid_result or uid_result.get('code') != 200:
        return {"error": "Failed to get user info"}
    uid = uid_result.get('account', {}).get('id')
    if not uid:
        return {"error": "Cannot determine user ID"}
    result = netease_request(f'/api/song/like/get?uid={uid}', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to get liked songs", "detail": result}
    ids = result.get('ids', [])
    return {"count": len(ids), "song_ids": ids[:200], "note": f"Showing first 200 of {len(ids)} liked songs" if len(ids) > 200 else None}

def get_user_level(params):
    """Get user level, total listen days, and cumulative play count."""
    # First get uid
    uid_result = netease_request('/api/w/nuser/account/get', method='GET')
    if not uid_result or uid_result.get('code') != 200:
        return {"error": "Failed to get user info"}
    uid = uid_result.get('account', {}).get('id')
    if not uid:
        return {"error": "Cannot determine user ID"}
    result = netease_request(f'/api/user/detail?uid={uid}', method='GET')
    if not result or result.get('code') != 200:
        # Compatibility fallback for older NetEase web endpoints.
        result = netease_request(f'/api/v1/user/detail/{uid}', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to get user detail", "detail": result}
    profile = result.get('profile', {})
    return {
        "level": result.get('level', profile.get('level')),
        "listen_songs": result.get('listenSongs', profile.get('listenSongs')),
        "create_days": result.get('createDays'),
        "create_time": result.get('createTime'),
        "nickname": profile.get('nickname'),
        "vip_type": profile.get('vipType'),
    }

# --- Tool Registry ---
STRING = {"type": "string"}
INTEGER = {"type": "integer"}
BOOLEAN = {"type": "boolean"}

def schema(properties=None, required=None):
    value = {"type": "object", "properties": properties or {}, "additionalProperties": False}
    if required:
        value["required"] = required
    return value


def tool(name, title, description, input_schema, *, read_only, destructive=False, ui=False):
    value = {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": input_schema,
        "outputSchema": {"type": "object", "additionalProperties": True},
        "annotations": {
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "openWorldHint": True,
        },
        "_meta": {
            "openai/toolInvocation/invoking": f"{title}…",
            "openai/toolInvocation/invoked": f"{title}完成",
        },
    }
    if ui:
        value["_meta"]["ui"] = {"resourceUri": MUSIC_CARD_URI}
        value["_meta"]["openai/outputTemplate"] = MUSIC_CARD_URI
    return value


TOOLS = [
    tool("search_song", "搜索歌曲", "按歌名、歌手或关键词搜索网易云歌曲，返回稳定歌曲 ID。",
         schema({"query": {**STRING, "minLength": 1}, "limit": {**INTEGER, "minimum": 1, "maximum": 10}}, ["query"]), read_only=True),
    tool("play_music", "打开歌曲", "搜索最匹配的歌曲并显示网易云歌曲卡片与可打开链接。",
         schema({"query": {**STRING, "minLength": 1}}, ["query"]), read_only=True, ui=True),
    tool("get_play_history", "查看听歌排行", "查看本周或全部时间的听歌排行。",
         schema({"all_time": BOOLEAN, "limit": {**INTEGER, "minimum": 1, "maximum": 100}}), read_only=True),
    tool("get_recent_plays", "查看最近播放", "查看带时间戳的最近播放事件。",
         schema({"limit": {**INTEGER, "minimum": 1, "maximum": 300}}), read_only=True),
    tool("get_current_playback", "查看当前播放位置", "根据最新播放事件估算手机网易云正在播放的歌曲、进度和当前歌词；返回估算标记与可信度。",
         schema({"include_lyrics": BOOLEAN}), read_only=True),
    tool("daily_recommend", "查看每日推荐", "读取今天的网易云个性化歌曲推荐。", schema(), read_only=True),
    tool("list_my_playlists", "列出我的歌单", "列出当前账号创建和收藏的歌单及其 ID。", schema(), read_only=True),
    tool("get_playlist_songs", "查看歌单歌曲", "读取指定歌单中的歌曲。",
         schema({"playlist_id": INTEGER}, ["playlist_id"]), read_only=True),
    tool("create_playlist", "创建歌单", "在当前网易云账号中创建真实歌单；执行前确认名称、公开性和描述。",
         schema({"name": {**STRING, "minLength": 1, "maxLength": 40}, "description": {**STRING, "maxLength": 1000}, "privacy": {"type": "integer", "enum": [0, 10]}}, ["name"]), read_only=False),
    tool("add_to_playlist", "添加歌曲到歌单", "把歌曲加入指定歌单；先读取并核对歌曲与歌单 ID。",
         schema({"playlist_id": INTEGER, "song_ids": STRING}, ["playlist_id", "song_ids"]), read_only=False),
    tool("remove_from_playlist", "从歌单删除歌曲", "从指定歌单移除歌曲；执行前必须让用户确认歌曲与歌单。",
         schema({"playlist_id": INTEGER, "song_ids": STRING}, ["playlist_id", "song_ids"]), read_only=False, destructive=True),
    tool("like_song", "更新红心状态", "给歌曲红心或取消红心；取消红心属于破坏性操作。",
         schema({"song_id": INTEGER, "like": BOOLEAN}, ["song_id", "like"]), read_only=False, destructive=True),
    tool("update_playlist_description", "修改歌单简介", "覆盖指定歌单的现有简介。",
         schema({"playlist_id": INTEGER, "description": {**STRING, "maxLength": 1000}}, ["playlist_id", "description"]), read_only=False),
    tool("reorder_playlist_tracks", "重排歌单", "用完整歌曲 ID 列表覆盖歌单顺序；遗漏 ID 会改变歌单内容，执行前必须确认。",
         schema({"playlist_id": INTEGER, "song_ids": STRING}, ["playlist_id", "song_ids"]), read_only=False, destructive=True),
    tool("get_song_lyrics", "读取歌词", "读取指定歌曲的原歌词与可用翻译。",
         schema({"song_id": INTEGER}, ["song_id"]), read_only=True),
    tool("get_song_details", "读取歌曲详情", "批量读取最多 50 首歌曲的专辑、时长与发行年份。",
         schema({"song_ids": STRING}, ["song_ids"]), read_only=True),
    tool("get_artist_hot_songs", "查看歌手热歌", "读取指定歌手最热门的 20 首歌曲。",
         schema({"artist_id": INTEGER}, ["artist_id"]), read_only=True),
    tool("get_personal_fm", "查看私人 FM", "读取当前账号的私人 FM 推荐。", schema(), read_only=True),
    tool("get_liked_songs", "查看红心列表", "读取当前账号的红心歌曲 ID 列表。", schema(), read_only=True),
    tool("get_user_level", "查看账号听歌档案", "读取当前账号等级、累计听歌数、注册天数和昵称。", schema(), read_only=True),
]

def get_user_level(params):
    """Get user level, listen stats, and account age."""
    uid_result = netease_request('/api/w/nuser/account/get', method='GET')
    if not uid_result or uid_result.get('code') != 200:
        return {"error": "Failed to get user info"}
    uid = uid_result.get('account', {}).get('id')
    if not uid:
        return {"error": "Cannot determine user ID"}
    result = netease_request(f'/api/user/detail?uid={uid}', method='GET')
    if not result or result.get('code') != 200:
        return {"error": "Failed to get user detail", "detail": result}
    profile = result.get('profile', {})
    return {
        "level": result.get('level', profile.get('level')),
        "listen_songs": result.get('listenSongs', profile.get('listenSongs')),
        "create_days": result.get('createDays'),
        "create_time": result.get('createTime'),
        "nickname": profile.get('nickname'),
        "vip_type": profile.get('vipType'),
    }

TOOL_DISPATCH = {
    "search_song": search_song,
    "play_music": play_music,
    "get_play_history": get_play_history,
    "get_recent_plays": get_recent_plays,
    "get_current_playback": get_current_playback,
    "daily_recommend": daily_recommend,
    "list_my_playlists": list_my_playlists,
    "get_playlist_songs": get_playlist_songs,
    "create_playlist": create_playlist,
    "add_to_playlist": add_to_playlist,
    "remove_from_playlist": remove_from_playlist,
    "like_song": like_song,
    "update_playlist_description": update_playlist_description,
    "reorder_playlist_tracks": reorder_playlist_tracks,
    "get_song_lyrics": get_song_lyrics,
    "get_song_details": get_song_details,
    "get_artist_hot_songs": get_artist_hot_songs,
    "get_personal_fm": get_personal_fm,
    "get_liked_songs": get_liked_songs,
    "get_user_level": get_user_level,
}

# --- MCP Protocol Handler ---
TOOL_INDEX = {item["name"]: item for item in TOOLS}


def validate_arguments(tool_spec, arguments):
    """Small JSON-schema subset sufficient for the schemas above."""
    if not isinstance(arguments, dict):
        return "arguments must be an object"
    schema_value = tool_spec["inputSchema"]
    properties = schema_value.get("properties", {})
    for required in schema_value.get("required", []):
        if required not in arguments:
            return f"missing required argument: {required}"
    unknown = set(arguments) - set(properties)
    if unknown and schema_value.get("additionalProperties") is False:
        return f"unknown argument(s): {', '.join(sorted(unknown))}"
    for name, value in arguments.items():
        rule = properties.get(name, {})
        expected = rule.get("type")
        valid = (
            expected == "string" and isinstance(value, str)
            or expected == "integer" and isinstance(value, int) and not isinstance(value, bool)
            or expected == "boolean" and isinstance(value, bool)
            or expected is None
        )
        if not valid:
            return f"{name} must be {expected}"
        if isinstance(value, str):
            if len(value) < rule.get("minLength", 0):
                return f"{name} is too short"
            if len(value) > rule.get("maxLength", len(value)):
                return f"{name} is too long"
        if isinstance(value, int) and not isinstance(value, bool):
            if value < rule.get("minimum", value) or value > rule.get("maximum", value):
                return f"{name} is out of range"
        if "enum" in rule and value not in rule["enum"]:
            return f"{name} must be one of {rule['enum']}"
    return None


def music_card_resource():
    html = UI_PATH.read_text(encoding="utf-8")
    return {
        "uri": MUSIC_CARD_URI,
        "mimeType": "text/html;profile=mcp-app",
        "text": html,
        "_meta": {
            "ui": {
                "prefersBorder": True,
                "csp": {
                    "resourceDomains": ["https://*.music.126.net"],
                    "connectDomains": [],
                },
            },
            "openai/widgetPrefersBorder": True,
            "openai/widgetCSP": {
                "resource_domains": ["https://*.music.126.net"],
                "connect_domains": [],
            },
        },
    }


class MCPHandler(http.server.BaseHTTPRequestHandler):
    server_version = f"NetEaseMusicMCP/{VERSION}"

    def _cors(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Authorization, Content-Type, MCP-Protocol-Version, MCP-Session-Id')
        self.send_header('Access-Control-Expose-Headers', 'MCP-Session-Id')

    def _json_response(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self._cors()
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _empty_response(self, status=204):
        self.send_response(status)
        self._cors()
        self.end_headers()

    def _rpc_error(self, req_id, code, message, status=200):
        self._json_response({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}, status)

    def _authorized(self):
        if not MCP_ACCESS_TOKEN:
            return True
        authorization = self.headers.get('Authorization', '')
        bearer = authorization[7:] if authorization.startswith('Bearer ') else ''
        query_token = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('token', [''])[0]
        return hmac.compare_digest(bearer, MCP_ACCESS_TOKEN) or hmac.compare_digest(query_token, MCP_ACCESS_TOKEN)

    def do_OPTIONS(self):
        self._empty_response()

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path.rstrip('/') or '/'
        if path == '/health':
            self._json_response({
                "status": "ok",
                "tools": len(TOOLS),
                "version": VERSION,
                "auth": "token" if MCP_ACCESS_TOKEN else "disabled",
                "netease_configured": bool(NETEASE_COOKIE),
            })
            return
        if not self._authorized():
            self._json_response({"error": "Unauthorized"}, 401)
            return
        if path == '/sse':
            self._handle_sse()
        elif path == '/mcp':
            self.send_response(405)
            self._cors()
            self.send_header('Allow', 'POST')
            self.end_headers()
        else:
            self._json_response({"error": "Not found"}, 404)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path.rstrip('/') or '/'
        if path not in ('/mcp', '/message'):
            self._json_response({"error": "Not found"}, 404)
            return
        if not self._authorized():
            self._json_response({"error": "Unauthorized"}, 401)
            return
        try:
            length = int(self.headers.get('Content-Length', 0))
        except ValueError:
            self._rpc_error(None, -32700, "Invalid Content-Length", 400)
            return
        if length > MAX_REQUEST_BYTES:
            self._rpc_error(None, -32600, "Request too large", 413)
            return
        try:
            body = json.loads(self.rfile.read(length)) if length else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._rpc_error(None, -32700, "Parse error", 400)
            return
        if not isinstance(body, dict) or body.get('jsonrpc') not in (None, '2.0'):
            self._rpc_error(body.get('id') if isinstance(body, dict) else None, -32600, "Invalid Request", 400)
            return

        method = body.get('method', '')
        req_id = body.get('id')
        if method.startswith('notifications/') or req_id is None:
            self._empty_response()
            return

        if method == 'initialize':
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                },
                "serverInfo": {"name": "netease-music-mcp", "version": VERSION},
                "instructions": SERVER_INSTRUCTIONS,
            }
        elif method == 'ping':
            result = {}
        elif method == 'tools/list':
            result = {"tools": TOOLS}
        elif method == 'resources/list':
            result = {"resources": [{
                "uri": MUSIC_CARD_URI,
                "name": "netease-music-card",
                "title": "网易云歌曲卡片",
                "description": "显示歌曲封面、歌名、歌手和网易云打开按钮。",
                "mimeType": "text/html;profile=mcp-app",
            }]}
        elif method == 'resources/read':
            uri = body.get('params', {}).get('uri')
            if uri != MUSIC_CARD_URI:
                self._rpc_error(req_id, -32002, f"Unknown resource: {uri}")
                return
            result = {"contents": [music_card_resource()]}
        elif method == 'tools/call':
            params = body.get('params', {})
            tool_name = params.get('name', '') if isinstance(params, dict) else ''
            arguments = params.get('arguments', {}) if isinstance(params, dict) else {}
            logger.info("Tool call: %s", tool_name)
            handler = TOOL_DISPATCH.get(tool_name)
            tool_spec = TOOL_INDEX.get(tool_name)
            if not handler or not tool_spec:
                result = {"content": [{"type": "text", "text": f"Unknown tool: {tool_name}"}], "isError": True}
            else:
                validation_error = validate_arguments(tool_spec, arguments)
                if validation_error:
                    result = {"content": [{"type": "text", "text": validation_error}], "isError": True}
                else:
                    try:
                        tool_result = handler(arguments)
                        is_error = isinstance(tool_result, dict) and "error" in tool_result
                        result = {
                            "structuredContent": tool_result,
                            "content": [{"type": "text", "text": json.dumps(tool_result, ensure_ascii=False)}],
                            "isError": is_error,
                        }
                    except Exception:
                        logger.exception("Tool error [%s]", tool_name)
                        result = {
                            "content": [{"type": "text", "text": "The tool failed unexpectedly. Check server logs."}],
                            "isError": True,
                        }
        else:
            self._rpc_error(req_id, -32601, f"Unknown method: {method}")
            return
        self._json_response({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _handle_sse(self):
        self.send_response(200)
        self._cors()
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('Connection', 'keep-alive')
        self.end_headers()
        query = urllib.parse.urlsplit(self.path).query
        suffix = f"&{query}" if query else ""
        endpoint = f"http://localhost:{PORT}/message?sessionId={SESSION_ID}{suffix}"
        self.wfile.write(f"event: endpoint\ndata: {endpoint}\n\n".encode())
        self.wfile.flush()
        try:
            while True:
                time.sleep(30)
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format, *args):
        logger.debug("HTTP %s", format % args)

class ThreadedHTTPServer(HTTPServer):
    def process_request(self, request, client_address):
        t = threading.Thread(target=self._handle, args=(request, client_address))
        t.daemon = True
        t.start()
    def _handle(self, request, client_address):
        try:
            self.finish_request(request, client_address)
        except:
            pass
        finally:
            self.shutdown_request(request)

if __name__ == '__main__':
    if not NETEASE_COOKIE:
        logger.warning("NETEASE_COOKIE is empty; account tools will not work until it is configured")
    if not MCP_ACCESS_TOKEN:
        logger.warning("MCP_ACCESS_TOKEN is empty; the MCP endpoint is publicly accessible")
    logger.info(f"Starting NetEase Music MCP Server v{VERSION} with {len(TOOLS)} tools on port {PORT}")
    server = ThreadedHTTPServer(('0.0.0.0', PORT), MCPHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Server shutting down")
        server.shutdown()
