"""ytdl.presets 核心单元测试。

覆盖：内置预设完整度、自定义预设的保存/更新/删除、内置预设删除保护、
输出模板合法性校验，以及 Windows 非法字符的预览清理。
数据库一律落在临时状态目录，不读写真实数据。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from ytdl.contracts import DownloadOptions
from ytdl.db import Database
from ytdl.presets import (
    BUILTIN_PRESETS,
    get_all_presets,
    get_preset_by_id,
    preview_filename,
    remove_custom_preset,
    save_custom_preset,
    validate_output_template,
)

DEFAULT_PRESET_ID = "video_1080p_mp4"


class PresetsTest(unittest.TestCase):
    def setUp(self) -> None:
        # 用临时目录隔离状态目录与数据库文件。
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._old_home = os.environ.get("YTDL_HOME")
        os.environ["YTDL_HOME"] = self._tmp.name
        self.addCleanup(self._restore_home)

        self.db = Database(Path(self._tmp.name) / "ytdl.db")
        self.db.init_schema()
        self.addCleanup(self.db.close)

    def _restore_home(self) -> None:
        if self._old_home is None:
            os.environ.pop("YTDL_HOME", None)
        else:
            os.environ["YTDL_HOME"] = self._old_home

    # ---------------------------------------------------------------- 内置预设
    def test_builtin_presets_complete(self) -> None:
        self.assertTrue(BUILTIN_PRESETS, "必须提供内置预设")

        ids = [preset.id for preset in BUILTIN_PRESETS]
        self.assertEqual(len(ids), len(set(ids)), "内置预设 id 不能重复")

        for preset in BUILTIN_PRESETS:
            self.assertTrue(preset.builtin)
            self.assertTrue(preset.id.strip())
            self.assertTrue(preset.name.strip())
            self.assertIsInstance(preset.options, DownloadOptions)
            self.assertIn(preset.options.mode, {"video", "audio", "custom"})

        self.assertIn(DEFAULT_PRESET_ID, ids, "默认预设必须存在于内置预设中")
        self.assertTrue(
            any(preset.options.mode == "audio" for preset in BUILTIN_PRESETS),
            "内置预设应包含纯音频预设",
        )
        self.assertTrue(
            any(preset.options.mode == "video" for preset in BUILTIN_PRESETS),
            "内置预设应包含视频预设",
        )

    def test_get_all_presets_contains_builtin(self) -> None:
        presets = get_all_presets(self.db)
        by_id = {preset.id: preset for preset in presets}

        self.assertGreaterEqual(len(presets), len(BUILTIN_PRESETS))
        for builtin in BUILTIN_PRESETS:
            self.assertIn(builtin.id, by_id)
            self.assertTrue(by_id[builtin.id].builtin)

    # ---------------------------------------------------------------- 自定义预设
    def test_save_custom_preset(self) -> None:
        preset = save_custom_preset(
            self.db,
            {
                "name": "我的 音频预设",
                "description": "测试用 自定义预设",
                "options": {
                    "mode": "audio",
                    "audio_format": "flac",
                    "audio_quality": "0",
                },
            },
        )

        self.assertTrue(preset.id.strip())
        self.assertFalse(preset.builtin)
        self.assertEqual(preset.name, "我的 音频预设")
        self.assertEqual(preset.options.mode, "audio")
        self.assertEqual(preset.options.audio_format, "flac")

        loaded = get_preset_by_id(self.db, preset.id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.name, "我的 音频预设")
        self.assertIn(preset.id, [item.id for item in get_all_presets(self.db)])

    def test_update_existing_custom_preset(self) -> None:
        created = save_custom_preset(
            self.db,
            {
                "name": "初始 名称",
                "description": "初始描述",
                "options": {"mode": "audio", "audio_format": "mp3"},
            },
        )

        updated = save_custom_preset(
            self.db,
            {
                "id": created.id,
                "name": "更新后 名称",
                "description": "更新后描述",
                "options": {"mode": "audio", "audio_format": "opus"},
            },
        )

        self.assertEqual(updated.id, created.id)
        self.assertEqual(updated.name, "更新后 名称")
        self.assertEqual(updated.options.audio_format, "opus")

        custom = [item for item in get_all_presets(self.db) if not item.builtin]
        self.assertEqual(len(custom), 1, "更新不应产生重复的自定义预设")

    def test_remove_custom_preset(self) -> None:
        preset = save_custom_preset(
            self.db,
            {
                "name": "待删除 预设",
                "description": "",
                "options": {"mode": "video", "container": "webm"},
            },
        )

        self.assertTrue(remove_custom_preset(self.db, preset.id))
        self.assertIsNone(get_preset_by_id(self.db, preset.id))
        self.assertFalse(remove_custom_preset(self.db, preset.id))

    def test_builtin_preset_cannot_be_removed(self) -> None:
        builtin_id = BUILTIN_PRESETS[0].id

        try:
            removed = remove_custom_preset(self.db, builtin_id)
        except ValueError:
            removed = False

        self.assertFalse(removed, "内置预设不允许删除")
        self.assertIsNotNone(get_preset_by_id(self.db, builtin_id))

    # ---------------------------------------------------------------- 模板校验与预览
    def test_validate_output_template(self) -> None:
        valid, message = validate_output_template("%(title)s [%(id)s].%(ext)s")
        self.assertTrue(valid)
        self.assertIsInstance(message, str)

        for template in ("", "   ", "%(title", "%(ext)s %("):
            valid, message = validate_output_template(template)
            self.assertFalse(valid, f"非法模板应被拒绝：{template!r}")
            self.assertIsInstance(message, str)
            self.assertTrue(message.strip(), "非法模板应给出中文提示")

    def test_preview_filename_renders_fields(self) -> None:
        sample = {
            "title": "我的 视频",
            "id": "abc123",
            "ext": "mp4",
            "uploader": "某频道",
        }

        preview = preview_filename("%(title)s [%(id)s].%(ext)s", sample)

        self.assertEqual(preview, "我的 视频 [abc123].mp4")

    def test_preview_filename_sanitizes_windows_chars(self) -> None:
        sample = {"title": 'a/b:c*?"<>|', "id": "abc123", "ext": "mp4"}

        preview = preview_filename("%(title)s [%(id)s].%(ext)s", sample)

        for char in '<>:"/\\|?*':
            self.assertNotIn(char, preview, f"预览文件名不应包含 Windows 非法字符 {char!r}")
        self.assertTrue(preview.endswith(".mp4"))

    def test_preview_filename_default_sample(self) -> None:
        preview = preview_filename("%(title)s [%(id)s].%(ext)s")

        self.assertTrue(preview.strip())
        self.assertNotIn("%(", preview, "默认样例也应完成占位符替换")


if __name__ == "__main__":
    unittest.main()
