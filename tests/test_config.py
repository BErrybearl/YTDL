"""ytdl.config 核心单元测试。

覆盖：默认配置、TOML 读写往返（中文与空格路径）、部分更新，
以及代理 URL 的合法校验与非法值拦截。
所有读写都落在 YTDL_HOME 指向的临时目录。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from ytdl.config import (
    load_config,
    save_config,
    update_config,
    validate_proxy_url,
)
from ytdl.contracts import (
    DEFAULT_CONCURRENCY,
    DEFAULT_OUTPUT_TEMPLATE,
    AppConfig,
    CookieMode,
    get_state_dir,
)


def norm_path(value: str | Path) -> str:
    """统一比较用的路径形式，兼容 Windows 大小写与分隔符。"""
    return os.path.normcase(os.path.normpath(str(value)))


class ConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        # 每次用例使用独立临时状态目录。
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._old_home = os.environ.get("YTDL_HOME")
        os.environ["YTDL_HOME"] = self._tmp.name
        self.addCleanup(self._restore_home)

        self.tmp_path = Path(self._tmp.name)

    def _restore_home(self) -> None:
        if self._old_home is None:
            os.environ.pop("YTDL_HOME", None)
        else:
            os.environ["YTDL_HOME"] = self._old_home

    def test_state_dir_uses_env(self) -> None:
        self.assertEqual(norm_path(get_state_dir()), norm_path(self.tmp_path))

    def test_default_config(self) -> None:
        config = load_config()

        self.assertIsInstance(config, AppConfig)
        self.assertTrue(config.download_dir)
        self.assertEqual(config.concurrency, DEFAULT_CONCURRENCY)
        self.assertEqual(config.cookie_mode, CookieMode.NONE.value)
        self.assertEqual(config.default_preset_id, "video_1080p_mp4")
        self.assertEqual(config.output_template, DEFAULT_OUTPUT_TEMPLATE)
        self.assertTrue(config.auto_dedup)

    def test_toml_roundtrip_with_chinese_and_spaces(self) -> None:
        download_dir = self.tmp_path / "下载 目录" / "视频 文件"
        download_dir.mkdir(parents=True, exist_ok=True)

        config = load_config()
        config.download_dir = str(download_dir)
        config.concurrency = 5
        config.proxy = "http://127.0.0.1:7890"
        config.theme = "dark"

        saved = save_config(config)
        self.assertIsInstance(saved, AppConfig)
        self.assertEqual(norm_path(saved.download_dir), norm_path(download_dir))
        self.assertTrue((self.tmp_path / "config.toml").is_file())

        loaded = load_config()
        self.assertEqual(norm_path(loaded.download_dir), norm_path(download_dir))
        self.assertEqual(loaded.concurrency, 5)
        self.assertEqual(loaded.proxy, "http://127.0.0.1:7890")
        self.assertEqual(loaded.theme, "dark")

    def test_update_config_partial(self) -> None:
        updated = update_config({"concurrency": 6, "theme": "light"})

        self.assertIsInstance(updated, AppConfig)
        self.assertEqual(updated.concurrency, 6)
        self.assertEqual(updated.theme, "light")

        loaded = load_config()
        self.assertEqual(loaded.concurrency, 6)
        self.assertEqual(loaded.theme, "light")
        # 未提供的字段保持默认值。
        self.assertEqual(loaded.default_preset_id, "video_1080p_mp4")
        self.assertEqual(loaded.cookie_mode, CookieMode.NONE.value)

    def test_validate_proxy_url_accepts_valid_values(self) -> None:
        for url in (
            "",
            "http://127.0.0.1:7890",
            "https://proxy.example.com:8443",
            "socks5://127.0.0.1:1080",
        ):
            with self.subTest(url=url):
                self.assertEqual(validate_proxy_url(url), url)

    def test_validate_proxy_url_rejects_invalid_values(self) -> None:
        for url in (
            "127.0.0.1:7890",
            "ftp://127.0.0.1:21",
            "http://",
            "://bad",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    validate_proxy_url(url)

    def test_invalid_proxy_is_not_persisted(self) -> None:
        before = load_config().proxy

        with self.assertRaises(ValueError):
            update_config({"proxy": "not-a-url"})

        self.assertEqual(load_config().proxy, before)

    def test_save_config_returns_same_state(self) -> None:
        config = load_config()
        config.concurrency = 2

        saved = save_config(config)

        self.assertEqual(saved.concurrency, 2)
        self.assertEqual(load_config().concurrency, 2)

    def test_youtube_client_config_roundtrip(self) -> None:
        updated = update_config({"youtube_client": "android_vr"})
        self.assertEqual(updated.youtube_client, "android_vr")
        self.assertEqual(load_config().youtube_client, "android_vr")
        with self.assertRaises(ValueError):
            update_config({"youtube_client": "invalid_client"})


if __name__ == "__main__":
    unittest.main()
