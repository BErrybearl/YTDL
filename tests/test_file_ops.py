"""ytdl.file_ops 纯离线单元测试。

覆盖单段 Range 解析、允许目录判定（穿越 / 前缀相似目录 / 符号链接）、
文件信息读取、安全删除与资源管理器打开。
所有操作都在临时目录内完成，不读写真实下载目录与状态目录。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from ytdl import file_ops
from ytdl.file_ops import (
    delete_local_file,
    inspect_file,
    is_path_allowed,
    open_in_explorer,
    parse_range_header,
)


class RangeHeaderTests(unittest.TestCase):
    def test_no_header_returns_none(self) -> None:
        self.assertIsNone(parse_range_header(None, 1024))

    def test_closed_range(self) -> None:
        self.assertEqual(parse_range_header("bytes=0-99", 1000), (0, 99))
        self.assertEqual(parse_range_header("bytes=10-19", 1000), (10, 19))
        # 只有一段时允许等于文件末尾
        self.assertEqual(parse_range_header("bytes=999-999", 1000), (999, 999))

    def test_open_ended_range(self) -> None:
        self.assertEqual(parse_range_header("bytes=500-", 1000), (500, 999))
        self.assertEqual(parse_range_header("bytes=0-", 1000), (0, 999))

    def test_end_beyond_file_is_clamped(self) -> None:
        self.assertEqual(parse_range_header("bytes=0-2000", 1000), (0, 999))
        self.assertEqual(parse_range_header("bytes=990-99999", 1000), (990, 999))

    def test_suffix_range(self) -> None:
        self.assertEqual(parse_range_header("bytes=-100", 1000), (900, 999))
        # 后缀长度超过文件大小时从头开始
        self.assertEqual(parse_range_header("bytes=-5000", 1000), (0, 999))

    def test_whitespace_and_case_are_accepted(self) -> None:
        self.assertEqual(parse_range_header(" bytes=0-9 ", 100), (0, 9))
        self.assertEqual(parse_range_header("\tBYTES=0-9\t", 100), (0, 9))

    def test_invalid_formats_raise(self) -> None:
        for header in (
            "",
            "bytes=",
            "bytes=-0",
            "bytes=-",
            "bytes=abc-def",
            "bytes=0",
            "bytes=1-2-3",
            "bytes=0-1,3-4",
            "items=0-9",
            "bytes 0-9",
        ):
            with self.subTest(header=header):
                with self.assertRaises(ValueError):
                    parse_range_header(header, 1000)

    def test_empty_file_always_raises(self) -> None:
        for header in ("bytes=0-", "bytes=0-0", "bytes=-1"):
            with self.subTest(header=header):
                with self.assertRaises(ValueError):
                    parse_range_header(header, 0)
        self.assertIsNone(parse_range_header(None, 0))

    def test_out_of_bounds_raises(self) -> None:
        for header, size in (
            ("bytes=2000-3000", 1000),
            ("bytes=1000-", 1000),
            ("bytes=5-4", 1000),
        ):
            with self.subTest(header=header, size=size):
                with self.assertRaises(ValueError):
                    parse_range_header(header, size)


class PathAllowedTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="YTDL 文件 操作 ")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

        self.allowed = self.root / "允许 目录"
        self.allowed.mkdir()
        self.outside = self.root / "外部 目录"
        self.outside.mkdir()

    def test_file_inside_root_is_allowed(self) -> None:
        target = self.allowed / "视频 1.mp4"
        target.write_text("x", encoding="utf-8")

        self.assertTrue(is_path_allowed(target, [self.allowed]))

    def test_missing_file_inside_root_is_allowed(self) -> None:
        # 仅按路径判定：文件尚未生成也在允许范围内。
        self.assertTrue(is_path_allowed(self.allowed / "尚未下载.mp4", [self.allowed]))

    def test_file_outside_root_is_rejected(self) -> None:
        target = self.outside / "视频.mp4"
        target.write_text("x", encoding="utf-8")

        self.assertFalse(is_path_allowed(target, [self.allowed]))

    def test_no_roots_rejects_everything(self) -> None:
        target = self.allowed / "视频.mp4"
        target.write_text("x", encoding="utf-8")

        self.assertFalse(is_path_allowed(target, []))

    def test_parent_traversal_is_rejected(self) -> None:
        target = self.outside / "视频.mp4"
        target.write_text("x", encoding="utf-8")
        sneaky = self.allowed / ".." / self.outside.name / "视频.mp4"

        self.assertFalse(is_path_allowed(sneaky, [self.allowed]))

    def test_redundant_segments_still_resolve_inside(self) -> None:
        sub = self.allowed / "子目录"
        sub.mkdir()
        target = sub / "视频.mp4"
        target.write_text("x", encoding="utf-8")

        self.assertTrue(is_path_allowed(self.allowed / "子目录" / ".." / "子目录" / "视频.mp4",
                                        [self.allowed]))

    def test_similar_prefix_directory_is_rejected(self) -> None:
        # 「dir」与「dir2」字符串前缀相同但目录不同，不能被判为允许。
        first = self.root / "dir"
        second = self.root / "dir2"
        first.mkdir(exist_ok=True)
        second.mkdir(exist_ok=True)
        target = second / "视频.mp4"
        target.write_text("x", encoding="utf-8")

        self.assertFalse(is_path_allowed(target, [first]))

    def test_symlinked_directory_escape_is_rejected(self) -> None:
        target = self.outside / "视频.mp4"
        target.write_text("x", encoding="utf-8")
        link = self.allowed / "快捷方式"
        try:
            os.symlink(self.outside, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不支持创建符号链接")
        self.addCleanup(link.unlink)

        self.assertFalse(is_path_allowed(link / "视频.mp4", [self.allowed]))


class DeleteLocalFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="YTDL 删除 测试 ")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.allowed = self.root / "下载 目录"
        self.allowed.mkdir()
        self.outside = self.root / "外部"
        self.outside.mkdir()

    def test_delete_inside_root(self) -> None:
        target = self.allowed / "要删除.mp4"
        target.write_text("data", encoding="utf-8")

        ok, message = delete_local_file(target, [self.allowed])

        self.assertTrue(ok)
        self.assertEqual(message, "文件已删除")
        self.assertFalse(target.exists())

    def test_delete_outside_root_is_refused(self) -> None:
        target = self.outside / "保留.mp4"
        target.write_text("data", encoding="utf-8")

        ok, message = delete_local_file(target, [self.allowed])

        self.assertFalse(ok)
        self.assertEqual(message, "文件不在允许的目录内")
        self.assertTrue(target.exists())

    def test_delete_missing_file(self) -> None:
        ok, message = delete_local_file(self.allowed / "不存在.mp4", [self.allowed])

        self.assertFalse(ok)
        self.assertEqual(message, "文件不存在或已被移动")

    def test_delete_directory_is_refused(self) -> None:
        directory = self.allowed / "一个目录"
        directory.mkdir()

        ok, message = delete_local_file(directory, [self.allowed])

        self.assertFalse(ok)
        self.assertEqual(message, "文件不存在或已被移动")
        self.assertTrue(directory.is_dir())


class OpenInExplorerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="YTDL 打开 测试 ")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_select_existing_file(self) -> None:
        target = self.root / "视频.mp4"
        target.write_text("x", encoding="utf-8")

        with patch.object(file_ops.os, "name", "nt"), \
                patch.object(file_ops.subprocess, "Popen") as popen:
            ok, message = open_in_explorer(target)

        self.assertTrue(ok)
        self.assertEqual(message, "已打开资源管理器")
        popen.assert_called_once_with(["explorer.exe", "/select,", str(target.resolve())])

    def test_open_existing_directory(self) -> None:
        folder = self.root / "下载 目录"
        folder.mkdir()

        with patch.object(file_ops.os, "name", "nt"), \
                patch.object(file_ops.subprocess, "Popen") as popen:
            ok, _ = open_in_explorer(folder)

        self.assertTrue(ok)
        popen.assert_called_once_with(["explorer.exe", str(folder.resolve())])

    def test_open_parent_of_missing_file(self) -> None:
        with patch.object(file_ops.os, "name", "nt"), \
                patch.object(file_ops.subprocess, "Popen") as popen:
            ok, _ = open_in_explorer(self.root / "没有.mp4")

        self.assertTrue(ok)
        popen.assert_called_once_with(["explorer.exe", str(self.root.resolve())])

    def test_missing_parent_is_reported(self) -> None:
        with patch.object(file_ops.subprocess, "Popen") as popen:
            ok, message = open_in_explorer(self.root / "没有" / "更深" / "x.mp4")

        self.assertFalse(ok)
        self.assertEqual(message, "文件不存在或已被移动")
        popen.assert_not_called()

    def test_non_windows_is_reported(self) -> None:
        target = self.root / "视频.mp4"
        target.write_text("x", encoding="utf-8")

        with patch.object(file_ops.os, "name", "posix"), \
                patch.object(file_ops.subprocess, "Popen") as popen:
            ok, message = open_in_explorer(target)

        self.assertFalse(ok)
        self.assertEqual(message, "此功能仅支持 Windows")
        popen.assert_not_called()

    def test_start_failure_is_reported(self) -> None:
        target = self.root / "视频.mp4"
        target.write_text("x", encoding="utf-8")

        with patch.object(file_ops.os, "name", "nt"), \
                patch.object(file_ops.subprocess, "Popen", Mock(side_effect=OSError("boom"))):
            ok, message = open_in_explorer(target)

        self.assertFalse(ok)
        self.assertEqual(message, "无法打开资源管理器")


class InspectFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="YTDL 检查 文件 ")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_existing_file(self) -> None:
        target = self.root / "视频 样例.mp4"
        target.write_bytes(b"0123456789")

        info = inspect_file(target)

        self.assertTrue(info["exists"])
        self.assertEqual(info["size"], 10)
        self.assertEqual(info["mime_type"], "video/mp4")
        self.assertEqual(info["name"], "视频 样例.mp4")

    def test_missing_file(self) -> None:
        info = inspect_file(self.root / "不存在.mkv")

        self.assertFalse(info["exists"])
        self.assertEqual(info["size"], 0)
        self.assertEqual(info["name"], "不存在.mkv")

    def test_directory_is_not_a_file(self) -> None:
        folder = self.root / "目录"
        folder.mkdir()

        info = inspect_file(folder)

        self.assertFalse(info["exists"])
        self.assertEqual(info["size"], 0)

    def test_unknown_extension_falls_back_to_octet_stream(self) -> None:
        target = self.root / "视频.未被识别的后缀"
        target.write_bytes(b"x")

        self.assertEqual(inspect_file(target)["mime_type"], "application/octet-stream")


if __name__ == "__main__":
    unittest.main()
