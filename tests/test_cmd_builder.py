"""ytdl.cmd_builder 核心纯逻辑单元测试。

覆盖：分辨率与容器、纯音频、精确流 ID、字幕与元数据、片段裁剪、
SponsorBlock、Cookie、代理、JS 运行时、输出模板，以及自定义参数的安全解析。
所有用例只构造命令行，不启动 yt-dlp、不联网。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from ytdl.cmd_builder import (
    FORBIDDEN_FLAGS,
    build_media_key,
    build_ytdlp_command,
    parse_extra_args,
)
from ytdl.contracts import AppConfig, CookieMode, DownloadOptions, EnvStatus


def arg_after(args: list[str], flag: str) -> str | None:
    """返回命令行中 flag 之后紧跟的值，找不到则返回 None。"""
    try:
        index = args.index(flag)
    except ValueError:
        return None
    if index + 1 >= len(args):
        return None
    return args[index + 1]


def contains_sequence(args: list[str], wanted: list[str]) -> bool:
    """判断 wanted 是否作为连续子序列出现在 args 中。"""
    size = len(wanted)
    if size == 0:
        return True
    return any(args[i : i + size] == wanted for i in range(len(args) - size + 1))


def has_path_arg(args: list[str], target: str) -> bool:
    """判断目标路径是否出现在某个参数中（允许与模板拼接）。"""
    target_norm = os.path.normcase(os.path.normpath(str(target)))
    for item in args:
        item_norm = os.path.normcase(os.path.normpath(str(item)))
        if target_norm and target_norm in item_norm:
            return True
    return False


class CmdBuilderTest(unittest.TestCase):
    def setUp(self) -> None:
        # 用临时目录隔离状态目录，避免触碰真实用户配置。
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._old_home = os.environ.get("YTDL_HOME")
        os.environ["YTDL_HOME"] = self._tmp.name
        self.addCleanup(self._restore_home)

        self.tmp_path = Path(self._tmp.name)
        self.output_dir = self.tmp_path / "下载 输出"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.config = AppConfig(download_dir=str(self.output_dir))

    def _restore_home(self) -> None:
        if self._old_home is None:
            os.environ.pop("YTDL_HOME", None)
        else:
            os.environ["YTDL_HOME"] = self._old_home

    @staticmethod
    def make_env(js_runtime: str | None = None, js_runtime_path: str | None = None) -> EnvStatus:
        return EnvStatus(
            python_version="3.12.0",
            yt_dlp_found=True,
            yt_dlp_path="yt-dlp",
            yt_dlp_version="2026.01.01",
            ffmpeg_found=True,
            ffmpeg_path="ffmpeg",
            js_runtime=js_runtime,
            js_runtime_path=js_runtime_path,
        )

    def build(self, options: DownloadOptions, config: AppConfig | None = None,
              env: EnvStatus | None = None, state_dir: Path | None = None) -> list[str]:
        return build_ytdlp_command(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            options,
            config or self.config,
            env or self.make_env(),
            state_dir=state_dir,
        )

    # ---------------------------------------------------------------- 视频
    def test_video_resolution_and_container(self) -> None:
        args = self.build(DownloadOptions(mode="video", max_height=720, container="mkv"))

        self.assertIn("https://www.youtube.com/watch?v=dQw4w9WgXcQ", args)
        self.assertEqual(arg_after(args, "--merge-output-format"), "mkv")
        self.assertIn("720", " ".join(args), "分辨率应体现在格式选择中")
        format_expr = arg_after(args, "-f")
        if format_expr is not None:
            self.assertIn("720", format_expr)

    def test_audio_only_extraction(self) -> None:
        args = self.build(
            DownloadOptions(mode="audio", audio_format="mp3", audio_quality="320K")
        )

        self.assertIn("-x", args)
        self.assertEqual(arg_after(args, "--audio-format"), "mp3")
        self.assertEqual(arg_after(args, "--audio-quality"), "320K")

    def test_exact_stream_ids_combined(self) -> None:
        args = self.build(
            DownloadOptions(mode="video", video_format_id="137", audio_format_id="140")
        )

        format_expr = arg_after(args, "-f") or ""
        self.assertIn("137", format_expr)
        self.assertIn("140", format_expr)
        self.assertIn("+", format_expr)

    def test_explicit_format_expression_wins(self) -> None:
        args = self.build(
            DownloadOptions(
                mode="custom",
                format_expr="bestvideo[height<=1440]+bestaudio/best",
                video_format_id="137",
                audio_format_id="140",
            )
        )

        self.assertEqual(
            arg_after(args, "-f"), "bestvideo[height<=1440]+bestaudio/best"
        )

    def test_subtitles_and_embedded_metadata(self) -> None:
        args = self.build(
            DownloadOptions(
                subtitles=True,
                subtitle_langs=["zh-Hans", "zh-Hant", "en"],
                embed_subtitles=True,
                embed_thumbnail=True,
                embed_metadata=True,
                embed_chapters=True,
            )
        )

        self.assertIn("--write-subs", args)
        self.assertEqual(arg_after(args, "--sub-langs"), "zh-Hans,zh-Hant,en")
        self.assertIn("--embed-subs", args)
        self.assertIn("--embed-thumbnail", args)
        self.assertIn("--embed-metadata", args)
        self.assertIn("--embed-chapters", args)

    def test_clip_sections(self) -> None:
        args = self.build(
            DownloadOptions(clip_start="00:01:20", clip_end="00:03:45")
        )

        section = arg_after(args, "--download-sections")
        self.assertIsNotNone(section, "裁剪必须使用 --download-sections")
        self.assertIn("00:01:20", section)
        self.assertIn("00:03:45", section)

    def test_sponsorblock_remove_and_mark(self) -> None:
        remove_args = self.build(
            DownloadOptions(
                sponsorblock_mode="remove",
                sponsorblock_categories=["sponsor", "selfpromo"],
            )
        )
        self.assertEqual(
            arg_after(remove_args, "--sponsorblock-remove"), "sponsor,selfpromo"
        )

        mark_args = self.build(
            DownloadOptions(
                sponsorblock_mode="mark",
                sponsorblock_categories=["sponsor"],
            )
        )
        self.assertEqual(arg_after(mark_args, "--sponsorblock-mark"), "sponsor")

        off_args = self.build(DownloadOptions(sponsorblock_mode="off"))
        joined = " ".join(off_args)
        self.assertNotIn("--sponsorblock-remove", joined)
        self.assertNotIn("--sponsorblock-mark", joined)

    # ---------------------------------------------------------------- Cookie / 代理
    def test_browser_cookies(self) -> None:
        config = AppConfig(
            download_dir=str(self.output_dir),
            cookie_mode=CookieMode.BROWSER.value,
            cookie_browser="edge",
        )
        args = self.build(DownloadOptions(), config=config)

        self.assertEqual(arg_after(args, "--cookies-from-browser"), "edge")

    def test_file_cookies_use_state_dir(self) -> None:
        # 预置一份 Cookie 文件，验证命令指向状态目录下的 cookies.txt。
        cookie_file = Path(self._tmp.name) / "cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        config = AppConfig(
            download_dir=str(self.output_dir),
            cookie_mode=CookieMode.FILE.value,
        )
        args = self.build(DownloadOptions(), config=config)

        cookie_path = arg_after(args, "--cookies")
        self.assertIsNotNone(cookie_path, "文件 Cookie 模式应使用 --cookies")
        self.assertEqual(
            os.path.normcase(os.path.normpath(cookie_path)),
            os.path.normcase(os.path.normpath(str(cookie_file))),
        )

    def test_file_cookies_use_custom_state_dir(self) -> None:
        state_dir = self.tmp_path / "自定义 状态"
        state_dir.mkdir()
        cookie_file = state_dir / "cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        config = AppConfig(cookie_mode=CookieMode.FILE.value)

        args = self.build(DownloadOptions(), config=config, state_dir=state_dir)

        self.assertEqual(arg_after(args, "--cookies"), str(cookie_file))

    def test_proxy_argument(self) -> None:
        config = AppConfig(
            download_dir=str(self.output_dir),
            proxy="socks5://127.0.0.1:1080",
        )
        args = self.build(DownloadOptions(), config=config)

        self.assertEqual(arg_after(args, "--proxy"), "socks5://127.0.0.1:1080")

    def test_js_runtimes(self) -> None:
        runtime_path = str(self.tmp_path / "JS 运行时" / "node.exe")
        env = self.make_env(js_runtime="node", js_runtime_path=runtime_path)
        args = self.build(DownloadOptions(), env=env)

        self.assertEqual(arg_after(args, "--js-runtimes"), f"node:{runtime_path}")

        for path in (None, ""):
            with self.subTest(path=path):
                env = self.make_env(js_runtime="node", js_runtime_path=path)
                args = self.build(DownloadOptions(), env=env)
                self.assertEqual(arg_after(args, "--js-runtimes"), "node")

        no_runtime_args = self.build(DownloadOptions(), env=self.make_env())
        self.assertNotIn("--js-runtimes", no_runtime_args)

    # ---------------------------------------------------------------- 输出与自定义参数
    def test_output_dir_and_template(self) -> None:
        template = "%(title)s [%(id)s].%(ext)s"
        options = DownloadOptions(
            output_dir=str(self.output_dir),
            output_template=template,
        )
        args = self.build(options)

        self.assertTrue(has_path_arg(args, str(self.output_dir)), "应包含输出目录")
        self.assertTrue(any(template in item for item in args), "应包含输出模板")

    def test_invalid_output_template_is_rejected(self) -> None:
        for template, message in (
            ("../%(title)s.%(ext)s", "不能包含上级目录"),
            ("", "输出模板不能为空"),
        ):
            with self.subTest(template=template):
                with self.assertRaisesRegex(ValueError, message):
                    self.build(DownloadOptions(output_template=template))

    def test_valid_extra_args_are_appended(self) -> None:
        options = DownloadOptions(extra_args="--limit-rate 5M --retries 3")
        args = self.build(options)

        self.assertTrue(
            contains_sequence(args, ["--limit-rate", "5M", "--retries", "3"]),
            "合法自定义参数应按原顺序追加",
        )

    def test_extra_args_parser_basics(self) -> None:
        self.assertEqual(parse_extra_args(""), [])
        self.assertEqual(parse_extra_args("   "), [])
        self.assertEqual(
            parse_extra_args("--limit-rate 5M --retries 3"),
            ["--limit-rate", "5M", "--retries", "3"],
        )

    def test_forbidden_flags_are_rejected(self) -> None:
        self.assertIn("--exec", FORBIDDEN_FLAGS)

        with self.assertRaises(ValueError):
            parse_extra_args("--exec echo hacked")

        with self.assertRaises(ValueError):
            parse_extra_args("--limit-rate 1M --exec echo hacked")

        # 构建命令时也必须再次拦截，避免绕过解析入口。
        with self.assertRaises(ValueError):
            self.build(DownloadOptions(extra_args="--exec echo hacked"))

    def test_build_media_key_is_stable(self) -> None:
        first = DownloadOptions(mode="video", container="mp4", max_height=1080)
        second = DownloadOptions(mode="video", container="mp4", max_height=1080)
        audio = DownloadOptions(mode="audio", audio_format="mp3")

        self.assertEqual(build_media_key(first), build_media_key(second))
        self.assertNotEqual(build_media_key(first), build_media_key(audio))
        self.assertIsInstance(build_media_key(first), str)

    def test_youtube_client_argument(self) -> None:
        default_args = self.build(DownloadOptions(), config=AppConfig(youtube_client="default"))
        self.assertNotIn("--extractor-args", default_args)

        vr_args = self.build(DownloadOptions(), config=AppConfig(youtube_client="android_vr"))
        self.assertTrue(
            contains_sequence(vr_args, ["--extractor-args", "youtube:player_client=android_vr"]),
            f"应注入 youtube:player_client=android_vr，实际：{vr_args}",
        )


if __name__ == "__main__":
    unittest.main()
