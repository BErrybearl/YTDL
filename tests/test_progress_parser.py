"""ytdl.progress_parser 核心纯逻辑单元测试。

覆盖：结构化 PROGRESS_PREFIX 解析、传统 [download] 兜底正则、
混流/后处理阶段识别、目标文件路径提取，以及常见错误的诊断文案。
所有用例只处理日志字符串，不启动子进程、不联网。
"""

from __future__ import annotations

import json
import unittest

from ytdl.progress_parser import (
    PROGRESS_PREFIX,
    PROGRESS_TEMPLATE,
    diagnose_error,
    parse_line,
)


def flatten(value) -> list:
    """把嵌套 dict/list 摊平成值列表，方便做宽松断言。"""
    result: list = []
    if isinstance(value, dict):
        for item in value.values():
            result.extend(flatten(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            result.extend(flatten(item))
    else:
        result.append(value)
    return result


def text_of(value) -> str:
    """返回所有字段拼接后的文本，用于包含关系断言。"""
    return " ".join(str(item) for item in flatten(value))


def numbers_of(value) -> list[float]:
    """提取所有可转为数字的值。"""
    result: list[float] = []
    for item in flatten(value):
        try:
            result.append(float(item))
        except (TypeError, ValueError):
            continue
    return result


def assert_contains_any(case: unittest.TestCase, text: str, tokens: list[str]) -> None:
    lowered = text.lower()
    case.assertTrue(
        any(token.lower() in lowered for token in tokens),
        f"文案未匹配任一关键词 {tokens}，实际内容：{text}",
    )


class ProgressTemplateTest(unittest.TestCase):
    def test_prefix_constant(self) -> None:
        self.assertEqual(PROGRESS_PREFIX, "__YTDL_PROG__:")

    def test_template_uses_prefix_and_format_fields(self) -> None:
        self.assertIsInstance(PROGRESS_TEMPLATE, str)
        self.assertTrue(PROGRESS_TEMPLATE.startswith(PROGRESS_PREFIX))
        self.assertIn("{", PROGRESS_TEMPLATE, "结构化模板应输出 JSON 对象")
        self.assertIn("%(", PROGRESS_TEMPLATE, "应使用 yt-dlp 进度字段占位符")


class StructuredParseTest(unittest.TestCase):
    def test_parse_structured_progress(self) -> None:
        payload = {
            "status": "downloading",
            "downloaded_bytes": 5242880,
            "total_bytes": 10485760,
            "speed": 1048576,
            "eta": 5,
            "filename": "C:/temp/我的 视频.mp4",
        }
        line = PROGRESS_PREFIX + json.dumps(payload, ensure_ascii=False)

        result = parse_line(line)

        self.assertIsInstance(result, dict)
        self.assertIn("C:/temp/我的 视频.mp4", text_of(result))
        # 允许实现返回 0-1 或 0-100 两种百分比口径。
        percentages = numbers_of(result)
        self.assertTrue(
            any(abs(value - 50.0) < 0.5 or abs(value - 0.5) < 0.005 for value in percentages),
            f"应能从字节数推算约 50% 进度，实际数值：{percentages}",
        )

    def test_structured_finished_status(self) -> None:
        payload = {
            "status": "finished",
            "downloaded_bytes": 10485760,
            "total_bytes": 10485760,
            "filename": "C:/temp/完成 文件.mp4",
        }
        result = parse_line(PROGRESS_PREFIX + json.dumps(payload, ensure_ascii=False))

        self.assertIsInstance(result, dict)
        self.assertIn("C:/temp/完成 文件.mp4", text_of(result))

    def test_invalid_structured_payload_returns_none(self) -> None:
        self.assertIsNone(parse_line(PROGRESS_PREFIX + "{不是合法 JSON"))
        self.assertIsNone(parse_line(PROGRESS_PREFIX))
        self.assertIsNone(parse_line(""))

    def test_unrelated_line_returns_none(self) -> None:
        self.assertIsNone(parse_line("这是一条普通日志"))
        self.assertIsNone(parse_line("[youtube] dQw4w9WgXcQ: Downloading webpage"))


class LegacyDownloadLineTest(unittest.TestCase):
    def test_classic_download_line(self) -> None:
        line = "[download]  42.3% of  100.00MiB at  2.50MiB/s ETA 00:39"

        result = parse_line(line)

        self.assertIsInstance(result, dict)
        legacy_text = text_of(result)
        self.assertIn("MiB/s", legacy_text, "应提取下载速度")
        self.assertTrue(
            any(abs(value - 42.3) < 0.2 for value in numbers_of(result)),
            f"应提取 42.3% 进度，实际数值：{numbers_of(result)}",
        )

    def test_classic_complete_line(self) -> None:
        line = "[download] 100% of  100.00MiB in 00:40"

        result = parse_line(line)

        self.assertIsInstance(result, dict)
        self.assertTrue(
            any(abs(value - 100.0) < 0.2 for value in numbers_of(result)),
            "应识别下载完成",
        )


class StageAndPathTest(unittest.TestCase):
    def test_merger_extracts_output_path(self) -> None:
        line = '[Merger] Merging formats into "C:/temp/视频 文件.mp4"'

        result = parse_line(line)

        self.assertIsInstance(result, dict)
        stage_text = text_of(result).lower()
        self.assertIn("C:/temp/视频 文件.mp4", text_of(result))
        self.assertIn("merging", stage_text)

    def test_postprocessing_extracts_output_path(self) -> None:
        line = "[ExtractAudio] Destination: C:/temp/音频 文件.mp3"

        result = parse_line(line)

        self.assertIsInstance(result, dict)
        stage_text = text_of(result).lower()
        self.assertIn("C:/temp/音频 文件.mp3", text_of(result))
        self.assertTrue(
            any(token in stage_text for token in ("postprocessing", "postprocess", "extract")),
            f"应识别后处理阶段，实际内容：{stage_text}",
        )


class DiagnoseErrorTest(unittest.TestCase):
    def diagnose(self, lines: list[str], exit_code: int = 1) -> tuple[str, str]:
        message, hint = diagnose_error(lines, exit_code)
        self.assertIsInstance(message, str)
        self.assertIsInstance(hint, str)
        self.assertTrue(message.strip(), "诊断消息不能为空")
        return message, hint

    def test_http_403(self) -> None:
        message, hint = self.diagnose(
            ["ERROR: unable to download video data: HTTP Error 403: Forbidden"]
        )
        assert_contains_any(self, message + " " + hint, ["403", "禁止", "拒绝", "无权限"])

    def test_bot_check(self) -> None:
        message, hint = self.diagnose(
            ["ERROR: [youtube] dQw4w9WgXcQ: Sign in to confirm you're not a bot"]
        )
        assert_contains_any(
            self, message + " " + hint, ["bot", "机器人", "登录", "验证", "cookie"]
        )

    def test_age_restriction(self) -> None:
        message, hint = self.diagnose(
            ["ERROR: [youtube] dQw4w9WgXcQ: Sign in to confirm your age"]
        )
        assert_contains_any(
            self, message + " " + hint, ["年龄", "age", "登录", "验证", "cookie"]
        )

    def test_missing_ffmpeg(self) -> None:
        message, hint = self.diagnose(
            ["ERROR: Postprocessing: ffmpeg not found. Please install or provide the path using --ffmpeg-location"]
        )
        assert_contains_any(self, message + " " + hint, ["ffmpeg", "安装", "未找到"])

    def test_network_timeout(self) -> None:
        message, hint = self.diagnose(
            ["ERROR: unable to download video data: The read operation timed out"]
        )
        assert_contains_any(self, message + " " + hint, ["超时", "timeout", "网络"])

    def test_unknown_error_still_returns_pair(self) -> None:
        message, hint = self.diagnose(["ERROR: something unexpected happened"], exit_code=2)
        self.assertTrue(message.strip())
        self.assertIsInstance(hint, str)


if __name__ == "__main__":
    unittest.main()
