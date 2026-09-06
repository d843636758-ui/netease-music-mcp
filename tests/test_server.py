import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request


ROOT = pathlib.Path(__file__).resolve().parents[1]
SERVER_PATH = ROOT / "server" / "mcp-server" / "server.py"
SPEC = importlib.util.spec_from_file_location("netease_mcp", SERVER_PATH)
SERVER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SERVER)


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        SERVER.MCP_ACCESS_TOKEN = "test-secret"
        cls.httpd = SERVER.ThreadedHTTPServer(("127.0.0.1", 0), SERVER.MCPHandler)
        cls.base_url = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=2)

    def post(self, payload, token="test-secret"):
        url = f"{self.base_url}/mcp"
        if token is not None:
            url += f"?token={token}"
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.loads(response.read())

    def test_registry_is_complete_and_annotated(self):
        self.assertEqual(len(SERVER.TOOLS), 20)
        self.assertEqual(set(SERVER.TOOL_INDEX), set(SERVER.TOOL_DISPATCH))
        self.assertIn("get_user_level", SERVER.TOOL_INDEX)
        for item in SERVER.TOOLS:
            self.assertIn("title", item)
            self.assertIn("annotations", item)
            self.assertIn("readOnlyHint", item["annotations"])

    def test_paas_environment_aliases(self):
        env = os.environ.copy()
        for name in ("NETEASE_COOKIE", "MCP_ACCESS_TOKEN", "MCP_PORT"):
            env.pop(name, None)
        env.update({"MUSIC_U": "music-secret", "PASSWORD": "mcp-secret", "PORT": "4567"})
        script = (
            "import importlib.util,json;"
            f"s=importlib.util.spec_from_file_location('alias_test',{str(SERVER_PATH)!r});"
            "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
            "print(json.dumps([m.NETEASE_COOKIE,m.MCP_ACCESS_TOKEN,m.PORT]))"
        )
        values = json.loads(subprocess.check_output([sys.executable, "-c", script], env=env, text=True))
        self.assertEqual(values, ["MUSIC_U=music-secret", "mcp-secret", 4567])

    def test_initialize_and_list_tools(self):
        status, payload = self.post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(status, 200)
        self.assertEqual(payload["result"]["serverInfo"]["version"], "4.1.0")
        self.assertEqual(payload["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("resources", payload["result"]["capabilities"])
        self.assertIn("destructive", payload["result"]["instructions"])

        _, listed = self.post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        self.assertEqual(len(listed["result"]["tools"]), 20)

    def test_private_endpoint_rejects_missing_token(self):
        with self.assertRaises(urllib.error.HTTPError) as raised:
            self.post({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=None)
        self.assertEqual(raised.exception.code, 401)

    def test_resource_can_be_read(self):
        _, payload = self.post({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "resources/read",
            "params": {"uri": SERVER.MUSIC_CARD_URI},
        })
        resource = payload["result"]["contents"][0]
        self.assertEqual(resource["mimeType"], "text/html;profile=mcp-app")
        self.assertIn("ui/notifications/tool-result", resource["text"])

    def test_invalid_tool_arguments_are_rejected_before_api_call(self):
        _, payload = self.post({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "search_song", "arguments": {"limit": 99}},
        })
        self.assertTrue(payload["result"]["isError"])
        self.assertIn("missing required argument", payload["result"]["content"][0]["text"])

    def test_get_user_level_uses_web_detail_path(self):
        calls = []
        responses = iter([
            {"code": 200, "account": {"id": 12345}},
            {"code": 200, "level": 9, "listenSongs": 4321, "createDays": 1000,
             "createTime": 1, "profile": {"nickname": "测试用户", "vipType": 0}},
        ])
        original = SERVER.netease_request

        def fake_request(path, **kwargs):
            calls.append((path, kwargs.get("method")))
            return next(responses)

        SERVER.netease_request = fake_request
        try:
            result = SERVER.get_user_level({})
        finally:
            SERVER.netease_request = original

        self.assertEqual(calls, [
            ("/api/w/nuser/account/get", "GET"),
            ("/api/user/detail?uid=12345", "GET"),
        ])
        self.assertEqual(result["level"], 9)
        self.assertEqual(result["nickname"], "测试用户")

    def test_play_music_returns_structured_card_data(self):
        original = SERVER.netease_request
        SERVER.netease_request = lambda *args, **kwargs: {
            "code": 200,
            "result": {"songs": [{
                "id": 123,
                "name": "测试歌",
                "artists": [{"name": "测试歌手"}],
                "album": {"name": "测试专辑", "picUrl": "https://p1.music.126.net/test.jpg"},
                "duration": 185000,
            }]},
        }
        try:
            _, payload = self.post({
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "play_music", "arguments": {"query": "测试"}},
            })
        finally:
            SERVER.netease_request = original
        result = payload["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["id"], 123)
        self.assertEqual(result["structuredContent"]["artist"], "测试歌手")
        self.assertEqual(result["structuredContent"]["duration_ms"], 185000)

    def test_current_playback_estimates_progress_and_lyric(self):
        original_request = SERVER.netease_request
        original_time = SERVER.time.time
        now_ms = 1_800_000_000_000
        responses = {
            "/api/play-record/song/list?limit=1": {
                "code": 200,
                "data": {"list": [{
                    "time": now_ms - 65_000,
                    "data": {
                        "id": 321,
                        "name": "测试播放",
                        "ar": [{"name": "测试歌手"}],
                        "al": {"name": "测试专辑"},
                        "dt": 200_000,
                    },
                }]},
            },
            "/api/song/lyric?id=321&lv=1&tv=1": {
                "code": 200,
                "lrc": {"lyric": "[00:30.00]上一句\n[01:00.00]这一句\n[01:10.00]下一句"},
            },
        }
        SERVER.netease_request = lambda path, **kwargs: responses[path]
        SERVER.time.time = lambda: now_ms / 1000
        try:
            result = SERVER.get_current_playback({"include_lyrics": True})
        finally:
            SERVER.netease_request = original_request
            SERVER.time.time = original_time

        self.assertEqual(result["status"], "likely_playing")
        self.assertEqual(result["position"]["display"], "1:05 / 3:20")
        self.assertEqual(result["position"]["progress_percent"], 32.5)
        self.assertEqual(result["lyrics_at_position"]["current"]["text"], "这一句")
        self.assertTrue(result["position"]["estimated"])

    def test_parse_lrc_accepts_netease_colon_centiseconds(self):
        entries = SERVER._parse_lrc(
            "[00:11.00]版权信息\n"
            "[00:22:00]穿过孔雀河畔旧城骨架\n"
            "[02:37:50]永不知倦 永不会退潮"
        )

        self.assertEqual(entries, [
            {"time_ms": 11_000, "text": "版权信息"},
            {"time_ms": 22_000, "text": "穿过孔雀河畔旧城骨架"},
            {"time_ms": 157_500, "text": "永不知倦 永不会退潮"},
        ])

    def test_current_playback_positions_colon_timestamp_lyrics(self):
        original_request = SERVER.netease_request
        original_time = SERVER.time.time
        now_ms = 1_800_000_000_000
        responses = {
            "/api/play-record/song/list?limit=1": {
                "code": 200,
                "data": {"list": [{
                    "playTime": now_ms - 157_000,
                    "data": {"id": 3399782205, "name": "一旅", "dt": 185_000},
                }]},
            },
            "/api/song/lyric?id=3399782205&lv=1&tv=1": {
                "code": 200,
                "lrc": {"lyric": (
                    "[00:11.00]【版权所有，未经许可，翻版必究】\n"
                    "[02:32:00]你有曾被地母轻吻的心涛\n"
                    "[02:37:00]永不知倦 永不会退潮\n"
                    "[02:40:00]赤双脚去天地 只须这一秒"
                )},
            },
        }
        SERVER.netease_request = lambda path, **kwargs: responses[path]
        SERVER.time.time = lambda: now_ms / 1000
        try:
            result = SERVER.get_current_playback({"include_lyrics": True})
        finally:
            SERVER.netease_request = original_request
            SERVER.time.time = original_time

        self.assertEqual(
            result["lyrics_at_position"]["current"]["text"],
            "永不知倦 永不会退潮",
        )
        self.assertEqual(
            result["lyrics_at_position"]["next"]["text"],
            "赤双脚去天地 只须这一秒",
        )

    def test_current_playback_advances_from_first_observation_without_timestamp(self):
        original_request = SERVER.netease_request
        original_time = SERVER.time.time
        song_response = {
            "code": 200,
            "data": {"list": [{"data": {
                "id": 654,
                "name": "无时间戳",
                "ar": [{"name": "测试歌手"}],
                "al": {"name": "测试专辑"},
                "dt": 180_000,
            }}]},
        }
        SERVER.netease_request = lambda path, **kwargs: song_response
        SERVER.PLAYBACK_STATE.update({"song_id": None, "first_seen_ms": None, "last_seen_ms": None})
        clock = iter([1_800_000_000.0, 1_800_000_012.0])
        SERVER.time.time = lambda: next(clock)
        try:
            first = SERVER.get_current_playback({"include_lyrics": False})
            second = SERVER.get_current_playback({"include_lyrics": False})
        finally:
            SERVER.netease_request = original_request
            SERVER.time.time = original_time

        self.assertEqual(first["position"]["position_ms"], 0)
        self.assertEqual(second["position"]["position_ms"], 12_000)
        self.assertEqual(second["timestamp_source"], "server_first_seen")
        self.assertEqual(second["position"]["confidence"], "low")


if __name__ == "__main__":
    unittest.main()
