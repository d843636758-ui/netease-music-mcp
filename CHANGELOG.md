# Changelog

## [4.1.1] - 2026-09-06

### Fixed
- Parse NetEase's `[mm:ss:cc]` lyric timestamps so current playback no longer
  gets stuck on intro credit or copyright lines.

All notable changes to this project will be documented in this file.

## [4.1.0] - 2026-09-06

### Added
- `get_current_playback`: estimates the current mobile playback position, progress percentage, and lyric line from the newest NetEase play event
- Explicit confidence and limitation fields so an estimated mobile playhead is never presented as exact
- Fallback observation clock for NetEase responses that omit every playback-event timestamp; repeated checks now advance instead of remaining at `0:00`

### Changed
- MCP Streamable HTTP protocol version updated to `2025-03-26`
- Account detail lookup follows upstream's current endpoint with a compatibility fallback
- Synced the latest changes from `Vael-KY/netease-music-mcp`

### Inspiration
- The lyric-player and playback-state presentation were informed by the frontend work in `Cheiineeey/netease-music-mcp`; the native NetEase app still does not expose an exact live playhead to a remote server.

## [4.0.0] - 2026-08-27

### Added
- ChatGPT-compatible MCP Apps song card for `play_music`
- Structured tool results, titles, safety annotations, and server instructions
- Optional private endpoint token via `MCP_ACCESS_TOKEN`
- Input validation, request-size limits, Docker health check, tests, and CI
- Registered the previously unreachable `get_user_level` tool (19 tools total)
- Backwards-compatible `MUSIC_U`, `PASSWORD`, and `PORT` environment aliases for easier PaaS deployment

### Changed
- Search and playback results now return normalized structured song data
- API failures no longer echo raw upstream exception details to clients

## [3.1.0] - 2026-08-26

### Added
- `get_song_lyrics` tool: Fetch lyrics and translations for any song
- `get_song_details` tool: Batch get song details (album, duration, release date)
- `get_artist_hot_songs` tool: Get an artist's top 20 most popular songs
- `get_personal_fm` tool: Get personalized FM recommendations
- `get_liked_songs` tool: Get full list of user's liked (red heart) song IDs
- Independent `NETEASE_CSRF` environment variable support (fallback to cookie extraction)

### Changed
- Refactored tool dispatch from if-elif chain to dictionary pattern
- Unified tool function signatures to accept `params` dict

## [3.0.0] - 2026-08-26

### Added
- `search_song` tool: Search by keyword without triggering playback
- `get_recent_plays` tool: Get actual play events with timestamps (not aggregated rankings)
- `reorder_playlist_tracks` tool: Reorder all tracks in a playlist
- Structured logging with configurable `LOG_LEVEL` environment variable
- try-except error handling for all NetEase API calls
- CONTRIBUTING.md (contribution guidelines)
- SECURITY.md (security policy and vulnerability reporting)
- This CHANGELOG.md

### Fixed
- `update_playlist_description` removed broken fallback endpoint

### Changed
- License changed from CC BY-NC-SA 4.0 to MIT
- Version bump to 3.0.0

### Acknowledgment
- Tool coverage planning for v3.0/v3.1 was inspired in part by community implementations, including [@Rainlxyl/netease-music-mcp-safe](https://github.com/Rainlxyl/netease-music-mcp-safe).

## [2.0.0] - 2026-07-10

### Changed
- Forked from Cheiineeey/netease-music-mcp and rewrote from scratch in one afternoon
- From 3 tools to 9 tools (331 lines, single file)
- Playlist operations from local database to real NetEase Cloud API
- Transport from SSE to Streamable HTTP (compatible with more clients)
- Removed Node.js proxy dependency, pure Python standard library

## [1.0.0] - Cheiineeey/netease-music-mcp

### Credit
- Original project by Elle & Matt
- 3 tools, SSE transport, Python + Node.js proxy, local database
