"""ytdl.parser 纯离线单元测试。

全部通过注入 runner 或 mock ``subprocess.run`` 得到 yt-dlp 的假输出，
不联网、不启动真实 yt-dlp；Cookie 路径落在临时 ``YTDL_HOME`` 下。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from ytdl.contracts import (
    AppConfig,
    CookieMode,
    EnvStatus,
    get_state_dir,
)
from ytdl.parser import build_format_matrix, normalize_url, parse_url, split_batch_urls

VIDEO_URL = "https://www.youtube.com/watch?v=abc123"
PLAYLIST_URL = "https://www.youtube.com/playlist?list=PL123"

# 覆盖视频流、音频流、音视频合流、无音视频流的辅助格式与残缺行。
RAW_FORMATS = [
    {
        "format_id": "137", "ext": "mp4", "vcodec": "avc1.640028", "acodec": "none",
        "resolution": "1920x1080", "height": 1080, "fps": 30, "tbr": 4000.5,
        "format_note": "1080p", "dynamic_range": "SDR",
    },
    {
        "format_id": "136", "ext": "mp4", "vcodec": "avc1.4d401f", "acodec": "none",
        "resolution": "1280x720", "height": 720, "fps": 30, "tbr": 2000.0,
    },
    {
        "format_id": "140", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2",
        "abr": 128.0, "tbr": 128.0, "filesize_approx": 3300000,
    },
    {
        "format_id": "18", "ext": "mp4", "vcodec": "avc1.42001E", "acodec": "mp4a.40.2",
        "resolution": "640x360", "height": 360, "tbr": 800.0,
    },
    {"format_id": "sb0", "ext": "mhtml", "vcodec": "none", "acodec": "none"},
    {"ext": "mp4", "vcodec": "avc1"},
    None,
]

VIDEO_INFO = {
    "_type": "video",
    "id": "abc123",
    "title": "示例 视频",
    "extractor": "youtube",
    "uploader": "示例频道",
    "duration": 212,
    "thumbnail": "https://img.example/abc123.jpg",
    "webpage_url": VIDEO_URL,
    "subtitles": {"zh-Hans": [{"ext": "vtt"}]},
    "automatic_captions": {"en": [{"ext": "vtt"}]},
    "chapters": [{"title": "开场", "start_time": 0.0, "end_time": 10.0}],
    "formats": RAW_FORMATS,
}

PLAYLIST_INFO = {
    "_type": "playlist",
    "id": "PL123",
    "title": "示例 合集",
    "extractor": "youtube",
    "webpage_url": PLAYLIST_URL,
    "entries": [
        {
            "id": "abc123", "playlist_index": 1, "title": "第一集",
            "webpage_url": VIDEO_URL, "duration": 212, "uploader": "示例频道",
            "thumbnails": [{"url": ""}, {"url": "https://img.example/1.jpg"}],
        },
        None,
        {
            "id": "def456", "playlist_index": 3, "title": "第三集",
            "url": "https://www.youtube.com/watch?v=def456", "duration": 61,
        },
    ],
}


def make_env(**overrides) -> EnvStatus:
    """构造一个已探测到最小工具集的 EnvStatus。"""
    data = {
        "python_version": "3.13.0",
        "yt_dlp_found": True,
        "yt_dlp_path": "yt-dlp",
        "js_runtime": None,
        "js_runtime_path": None,
    }
    data.update(overrides)
    return EnvStatus(**data)


def fake_runner(code: int = 0, stdout: str = "", stderr: str = ""):
    """返回固定输出的假 runner，并记录收到的 argv。"""
    calls: list[list[str]] = []

    def runner(argv):
        calls.append(list(argv))
        return code, stdout, stderr

    runner.calls = calls  # type: ignore[attr-defined]
    return runner


class UrlHandlingTests(unittest.TestCase):
    def test_normalize_url_accepts_http_and_https(self) -> None:
        self.assertEqual(normalize_url("  https://youtu.be/abc123  "), "https://youtu.be/abc123")
        self.assertEqual(normalize_url("http://127.0.0.1:8000/a"), "http://127.0.0.1:8000/a")

    def test_normalize_url_strips_wrapping_quotes(self) -> None:
        self.assertEqual(normalize_url('"https://youtu.be/abc123"'), "https://youtu.be/abc123")
        self.assertEqual(normalize_url("'https://youtu.be/abc123'"), "https://youtu.be/abc123")
        # 只剥成对的引号，单侧引号保留并因此判定非法
        with self.assertRaises(ValueError):
            normalize_url("'https://youtu.be/abc123")

    def test_normalize_url_rejects_invalid_values(self) -> None:
        for raw in (
            "",
            "youtu.be/abc123",
            "ftp://youtu.be/abc123",
            "https://",
            "https://youtu.be/abc 123",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    normalize_url(raw)

    def test_split_batch_urls_dedupes_and_skips_comments(self) -> None:
        text = (
            "# 注释行\n"
            "https://youtu.be/abc123\n"
            "\n"
            "  https://youtu.be/abc123  \n"
            "https://youtu.be/def456\n"
        )

        self.assertEqual(
            split_batch_urls(text),
            ["https://youtu.be/abc123", "https://youtu.be/def456"],
        )

    def test_split_batch_urls_rejects_bad_line(self) -> None:
        with self.assertRaises(ValueError):
            split_batch_urls("https://youtu.be/abc123\n不是链接\n")


class FormatMatrixTests(unittest.TestCase):
    def test_matrix_splits_and_sorts_formats(self) -> None:
        matrix = build_format_matrix(RAW_FORMATS)

        self.assertEqual([f.format_id for f in matrix["video_formats"]], ["137", "136"])
        self.assertEqual([f.format_id for f in matrix["audio_formats"]], ["140"])
        self.assertEqual([f.format_id for f in matrix["combined_formats"]], ["18"])
        self.assertEqual(matrix["video_formats"][0].height, 1080)
        self.assertEqual(matrix["video_formats"][0].kind, "video")
        self.assertEqual(matrix["video_formats"][0].format_note, "1080p")
        self.assertEqual(matrix["audio_formats"][0].kind, "audio")
        self.assertEqual(matrix["audio_formats"][0].filesize_approx, 3300000)
        self.assertEqual(matrix["combined_formats"][0].kind, "combined")

    def test_matrix_ignores_missing_or_auxiliary_rows(self) -> None:
        matrix = build_format_matrix([
            None,
            {},
            {"format_id": "x"},
            {"format_id": "sb0", "vcodec": "none", "acodec": "none"},
        ])

        self.assertEqual(matrix, {"video_formats": [], "audio_formats": [], "combined_formats": []})

    def test_matrix_handles_empty_input(self) -> None:
        matrix = build_format_matrix([])

        self.assertEqual(matrix["video_formats"], [])
        self.assertEqual(matrix["audio_formats"], [])
        self.assertEqual(matrix["combined_formats"], [])


class ParseVideoTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="YTDL 解析 测试 ")
        self.addCleanup(tmp.cleanup)
        self._home_patch = patch.dict(os.environ, {"YTDL_HOME": tmp.name})
        self._home_patch.start()
        self.addCleanup(self._home_patch.stop)

    def test_single_video_metadata(self) -> None:
        runner = fake_runner(0, json.dumps(VIDEO_INFO, ensure_ascii=False))

        media = parse_url(VIDEO_URL, AppConfig(), env=make_env(), runner=runner)

        self.assertEqual(media.kind, "video")
        self.assertEqual(media.url, VIDEO_URL)
        self.assertEqual(media.video_id, "abc123")
        self.assertEqual(media.title, "示例 视频")
        self.assertEqual(media.extractor, "youtube")
        self.assertEqual(media.uploader, "示例频道")
        self.assertEqual(media.duration, 212)
        self.assertEqual(media.thumbnail, "https://img.example/abc123.jpg")
        self.assertEqual(media.webpage_url, VIDEO_URL)
        self.assertEqual(media.subtitles, ["zh-Hans"])
        self.assertEqual(media.auto_subtitles, ["en"])
        self.assertEqual(len(media.chapters), 1)
        self.assertEqual(media.entries, [])
        self.assertEqual(media.entry_count, 0)
        self.assertEqual([f.format_id for f in media.video_formats], ["137", "136"])
        self.assertEqual([f.format_id for f in media.audio_formats], ["140"])
        self.assertEqual([f.format_id for f in media.combined_formats], ["18"])

    def test_thumbnail_falls_back_to_last_thumbnail_entry(self) -> None:
        info = dict(VIDEO_INFO)
        info.pop("thumbnail")
        info["thumbnails"] = [{"url": "https://img.example/小.jpg"},
                              {"url": ""},
                              {"url": "https://img.example/大.jpg"}]
        runner = fake_runner(0, json.dumps(info, ensure_ascii=False))

        media = parse_url(VIDEO_URL, AppConfig(), env=make_env(), runner=runner)

        self.assertEqual(media.thumbnail, "https://img.example/大.jpg")

    def test_missing_optional_fields_get_defaults(self) -> None:
        runner = fake_runner(0, json.dumps({"id": "minimal"}))

        media = parse_url(VIDEO_URL, AppConfig(), env=make_env(), runner=runner)

        self.assertEqual(media.kind, "video")
        self.assertEqual(media.video_id, "minimal")
        self.assertEqual(media.title, "")
        self.assertIsNone(media.duration)
        # 缺少 webpage_url 时回落到请求地址
        self.assertEqual(media.webpage_url, VIDEO_URL)
        self.assertEqual(media.thumbnail, "")
        self.assertEqual(media.entries, [])


class ParsePlaylistTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="YTDL 合集 测试 ")
        self.addCleanup(tmp.cleanup)
        self._home_patch = patch.dict(os.environ, {"YTDL_HOME": tmp.name})
        self._home_patch.start()
        self.addCleanup(self._home_patch.stop)

    def test_playlist_entries(self) -> None:
        runner = fake_runner(0, json.dumps(PLAYLIST_INFO, ensure_ascii=False))

        media = parse_url(PLAYLIST_URL, AppConfig(), env=make_env(), runner=runner)

        self.assertEqual(media.kind, "playlist")
        self.assertEqual(media.title, "示例 合集")
        self.assertEqual(media.entry_count, 2)
        self.assertEqual([e.index for e in media.entries], [1, 3])
        first = media.entries[0]
        self.assertEqual(first.video_id, "abc123")
        self.assertEqual(first.url, VIDEO_URL)
        self.assertEqual(first.title, "第一集")
        self.assertEqual(first.duration, 212)
        self.assertEqual(first.uploader, "示例频道")
        self.assertEqual(first.thumbnail, "https://img.example/1.jpg")
        # 第二项为 None 被跳过；第三项只有 url 字段，按 url 回落
        self.assertEqual(media.entries[1].url, "https://www.youtube.com/watch?v=def456")

    def test_multi_video_is_treated_as_playlist(self) -> None:
        info = {"_type": "multi_video", "id": "mv", "entries": [{"id": "a", "title": "A"}]}
        runner = fake_runner(0, json.dumps(info))

        media = parse_url(PLAYLIST_URL, AppConfig(), env=make_env(), runner=runner)

        self.assertEqual(media.kind, "playlist")
        self.assertEqual(media.entry_count, 1)
        # 缺少 playlist_index 时按顺序补号
        self.assertEqual(media.entries[0].index, 1)

    def test_entries_list_without_type_is_playlist(self) -> None:
        runner = fake_runner(0, json.dumps({"id": "x", "entries": []}))

        media = parse_url(PLAYLIST_URL, AppConfig(), env=make_env(), runner=runner)

        self.assertEqual(media.kind, "playlist")
        self.assertEqual(media.entry_count, 0)


class ParseCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="YTDL 命令 测试 ")
        self.addCleanup(tmp.cleanup)
        self._home_patch = patch.dict(os.environ, {"YTDL_HOME": tmp.name})
        self._home_patch.start()
        self.addCleanup(self._home_patch.stop)

    def test_argv_contains_default_flags_and_url_last(self) -> None:
        runner = fake_runner(0, json.dumps(VIDEO_INFO))

        parse_url(VIDEO_URL, AppConfig(), env=make_env(), runner=runner)

        argv = runner.calls[0]
        self.assertEqual(argv[0], "yt-dlp")
        self.assertIn("--ignore-config", argv)
        self.assertIn("--dump-single-json", argv)
        self.assertIn("--no-warnings", argv)
        self.assertIn("--flat-playlist", argv)
        self.assertIn("--encoding", argv)
        self.assertEqual(argv[-2:], ["--", VIDEO_URL])
        self.assertNotIn("--proxy", argv)
        self.assertNotIn("--cookies", argv)
        self.assertNotIn("--cookies-from-browser", argv)
        self.assertNotIn("--extractor-args", argv)

    def test_proxy_youtube_client_and_cookie_file(self) -> None:
        config = AppConfig(
            proxy="socks5://127.0.0.1:1080",
            youtube_client="android_vr",
            cookie_mode=CookieMode.FILE.value,
        )
        runner = fake_runner(0, json.dumps(VIDEO_INFO))

        parse_url(VIDEO_URL, config, env=make_env(), runner=runner)

        argv = runner.calls[0]
        self.assertEqual(argv[argv.index("--proxy") + 1], "socks5://127.0.0.1:1080")
        self.assertEqual(argv[argv.index("--extractor-args") + 1],
                         "youtube:player_client=android_vr")
        self.assertEqual(argv[argv.index("--cookies") + 1],
                         str(get_state_dir() / "cookies.txt"))
        self.assertNotIn("--cookies-from-browser", argv)

    def test_browser_cookie_mode(self) -> None:
        config = AppConfig(cookie_mode=CookieMode.BROWSER.value, cookie_browser="chrome")
        runner = fake_runner(0, json.dumps(VIDEO_INFO))

        parse_url(VIDEO_URL, config, env=make_env(), runner=runner)

        argv = runner.calls[0]
        self.assertEqual(argv[argv.index("--cookies-from-browser") + 1], "chrome")
        self.assertNotIn("--cookies", argv)

    def test_js_runtime_from_env_includes_path(self) -> None:
        env = make_env(js_runtime="deno", js_runtime_path="C:/tools/deno.exe")
        runner = fake_runner(0, json.dumps(VIDEO_INFO))

        parse_url(VIDEO_URL, AppConfig(), env=env, runner=runner)

        argv = runner.calls[0]
        self.assertEqual(argv[argv.index("--js-runtimes") + 1], "deno:C:/tools/deno.exe")

    def test_js_runtime_detected_from_path_when_env_missing(self) -> None:
        runner = fake_runner(0, json.dumps(VIDEO_INFO))

        with patch("ytdl.parser.shutil.which", side_effect=lambda name: {
            "deno": None, "node": "C:/tools/node.exe",
        }.get(name)):
            parse_url(VIDEO_URL, AppConfig(), runner=runner)

        argv = runner.calls[0]
        self.assertEqual(argv[argv.index("--js-runtimes") + 1], "node")

    def test_no_js_runtime_omits_flag(self) -> None:
        runner = fake_runner(0, json.dumps(VIDEO_INFO))

        with patch("ytdl.parser.shutil.which", return_value=None):
            parse_url(VIDEO_URL, AppConfig(), runner=runner)

        self.assertNotIn("--js-runtimes", runner.calls[0])

    def test_default_runner_calls_subprocess(self) -> None:
        completed = CompletedProcess([], 0, stdout=json.dumps(VIDEO_INFO), stderr="")

        with patch("ytdl.parser.subprocess.run", return_value=completed) as run:
            media = parse_url(VIDEO_URL, AppConfig(), env=make_env())

        self.assertEqual(media.title, "示例 视频")
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "yt-dlp")
        self.assertEqual(argv[-1], VIDEO_URL)

    def test_runner_os_error_becomes_runtime_error(self) -> None:
        def broken_runner(argv):
            raise OSError("找不到程序")

        with self.assertRaises(RuntimeError) as ctx:
            parse_url(VIDEO_URL, AppConfig(), env=make_env(), runner=broken_runner)

        self.assertIn("无法启动 yt-dlp", str(ctx.exception))


class ParseFailureTests(unittest.TestCase):
    """yt-dlp 非零退出码时给出中文诊断，不触发真实子进程。"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="YTDL 失败 测试 ")
        self.addCleanup(tmp.cleanup)
        self._home_patch = patch.dict(os.environ, {"YTDL_HOME": tmp.name})
        self._home_patch.start()
        self.addCleanup(self._home_patch.stop)

    def assert_failure(self, code: int, stderr: str, title: str, hint_keyword: str = "") -> str:
        runner = fake_runner(code, "", stderr)

        with self.assertRaises(RuntimeError) as ctx:
            parse_url(VIDEO_URL, AppConfig(), env=make_env(), runner=runner)

        message = str(ctx.exception)
        self.assertTrue(message.startswith(f"{title}："), message)
        self.assertIn("原始信息", message)
        if hint_keyword:
            self.assertIn(hint_keyword, message)
        return message

    def test_human_verification_is_diagnosed(self) -> None:
        self.assert_failure(
            1,
            "ERROR: [youtube] abc123: Sign in to confirm you're not a bot. "
            "Use --cookies-from-browser to pass cookies.",
            "网站拒绝访问",
            "Cookie",
        )

    def test_http_403_is_diagnosed(self) -> None:
        self.assert_failure(
            1, "ERROR: unable to download video data: HTTP Error 403: Forbidden",
            "网站拒绝访问",
        )

    def test_login_required_is_diagnosed(self) -> None:
        self.assert_failure(
            1,
            "ERROR: [youtube] abc123: Private video. Sign in if you've been granted access",
            "视频有访问限制",
        )

    def test_network_timeout_is_diagnosed(self) -> None:
        self.assert_failure(
            1, "ERROR: [youtube] abc123: Read timed out", "网络或代理连接失败", "网络"
        )

    def test_proxy_failure_is_diagnosed(self) -> None:
        self.assert_failure(
            1, "ERROR: You have requested a proxy, but proxy connection failed",
            "网络或代理连接失败",
        )

    def test_unavailable_video_is_diagnosed(self) -> None:
        self.assert_failure(
            1, "ERROR: [youtube] abc123: Video unavailable", "视频不可用"
        )

    def test_missing_ffmpeg_is_diagnosed(self) -> None:
        self.assert_failure(
            1, "ERROR: Postprocessing: ffprobe and ffmpeg not found. Please install them",
            "缺少 FFmpeg 工具",
        )

    def test_unknown_failure_uses_generic_message(self) -> None:
        message = self.assert_failure(2, "ERROR: 未知原因", "下载失败")

        self.assertIn("退出码 2", message)

    def test_empty_stderr_reports_exit_code(self) -> None:
        message = self.assert_failure(3, "", "下载失败")

        self.assertIn("退出码 3", message)

    def test_invalid_json_output(self) -> None:
        runner = fake_runner(0, "not json")

        with self.assertRaises(ValueError) as ctx:
            parse_url(VIDEO_URL, AppConfig(), env=make_env(), runner=runner)

        self.assertIn("不是有效 JSON", str(ctx.exception))

    def test_non_object_json_output(self) -> None:
        runner = fake_runner(0, "[]")

        with self.assertRaises(ValueError) as ctx:
            parse_url(VIDEO_URL, AppConfig(), env=make_env(), runner=runner)

        self.assertIn("未返回媒体对象", str(ctx.exception))

    def test_invalid_url_without_spawning_process(self) -> None:
        runner = fake_runner(0, json.dumps(VIDEO_INFO))

        with self.assertRaises(ValueError):
            parse_url("youtu.be/abc123", AppConfig(), env=make_env(), runner=runner)

        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()
