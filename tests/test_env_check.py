"""ytdl.env_check 纯离线单元测试。

通过 mock ``shutil.which`` / ``subprocess.run`` 与临时文件模拟各工具的可执行文件，
覆盖 yt-dlp、ffmpeg / ffprobe（含 WinGet Links 与 imageio-ffmpeg 回退）、
Deno / Node.js 的探测逻辑，以及版本探测失败与升级提示。
不联网、不启动任何真实外部程序。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from ytdl import env_check
from ytdl.contracts import EnvStatus, get_state_dir
from ytdl.env_check import (
    check_environment,
    find_ffmpeg,
    find_ffprobe,
    find_js_runtime,
    find_yt_dlp,
    upgrade_yt_dlp,
)


def make_executable(path: Path) -> Path:
    """在指定路径放一个可执行的假程序。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("fake binary", encoding="utf-8")
    path.chmod(0o755)
    return path


class EnvCheckBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="YTDL 环境 测试 ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # 状态目录、LOCALAPPDATA 与 Python 目录全部指向临时目录。
        self._env_patch = patch.dict(
            os.environ,
            {"YTDL_HOME": str(self.root / "状态 目录"), "LOCALAPPDATA": str(self.root / "LocalAppData")},
        )
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)

        self.python_dir = self.root / "PyHome"
        self._exe_patch = patch.object(env_check.sys, "executable", str(self.python_dir / "python.exe"))
        self._exe_patch.start()
        self.addCleanup(self._exe_patch.stop)

        self.state_dir = get_state_dir()
        self.winget_links = self.root / "LocalAppData" / "Microsoft" / "WinGet" / "Links"

    def tool(self, path: Path) -> str:
        return str(make_executable(path))


class FindYtDlpTests(EnvCheckBase):
    def test_prefers_python_scripts_directory(self) -> None:
        expected = self.tool(self.python_dir / "Scripts" / "yt-dlp.exe")
        # 同时放好 venv 与 PATH 版本，验证优先级
        make_executable(self.state_dir / "venv" / "Scripts" / "yt-dlp.exe")
        with patch.object(env_check.shutil, "which", return_value="C:/path/yt-dlp.exe"):
            self.assertEqual(find_yt_dlp(), expected)

    def test_falls_back_to_python_directory(self) -> None:
        expected = self.tool(self.python_dir / "yt-dlp.exe")
        with patch.object(env_check.shutil, "which", return_value=None):
            self.assertEqual(find_yt_dlp(), expected)

    def test_falls_back_to_state_venv(self) -> None:
        expected = self.tool(self.state_dir / "venv" / "Scripts" / "yt-dlp.exe")
        with patch.object(env_check.shutil, "which", return_value=None):
            self.assertEqual(find_yt_dlp(), expected)

    def test_falls_back_to_path_lookup(self) -> None:
        with patch.object(env_check.shutil, "which", return_value="C:/tools/yt-dlp.exe") as which:
            self.assertEqual(find_yt_dlp(), "C:/tools/yt-dlp.exe")
        which.assert_called_once_with("yt-dlp")

    def test_returns_none_when_missing(self) -> None:
        with patch.object(env_check.shutil, "which", return_value=None):
            self.assertIsNone(find_yt_dlp())


class FindFfmpegTests(EnvCheckBase):
    def test_prefers_path_lookup(self) -> None:
        self.tool(self.winget_links / "ffmpeg.exe")
        with patch.object(env_check.shutil, "which", return_value="C:/tools/ffmpeg.exe"):
            self.assertEqual(find_ffmpeg(), "C:/tools/ffmpeg.exe")

    def test_finds_winget_links_copy(self) -> None:
        expected = self.tool(self.winget_links / "ffmpeg.exe")
        with patch.object(env_check.shutil, "which", return_value=None):
            self.assertEqual(find_ffmpeg(), expected)

    def test_finds_state_bin_copy_first(self) -> None:
        expected = self.tool(self.state_dir / "bin" / "ffmpeg.exe")
        self.tool(self.winget_links / "ffmpeg.exe")
        with patch.object(env_check.shutil, "which", return_value=None):
            self.assertEqual(find_ffmpeg(), expected)

    def test_accepts_winget_shim_without_extension(self) -> None:
        # WinGet Links 里也可能是无扩展名的 shim。
        expected = self.tool(self.winget_links / "ffmpeg")
        with patch.object(env_check.shutil, "which", return_value=None):
            self.assertEqual(find_ffmpeg(), expected)

    def test_falls_back_to_imageio_ffmpeg(self) -> None:
        bundled = self.tool(self.root / "imageio" / "ffmpeg-win64.exe")
        module = types.ModuleType("imageio_ffmpeg")
        module.get_ffmpeg_exe = lambda: str(bundled)  # type: ignore[attr-defined]

        with patch.object(env_check.shutil, "which",
                          side_effect=lambda name: name if name == str(bundled) else None), \
                patch.dict(sys.modules, {"imageio_ffmpeg": module}):
            self.assertEqual(find_ffmpeg(), str(bundled))

    def test_returns_none_when_imageio_unavailable(self) -> None:
        with patch.object(env_check.shutil, "which", return_value=None), \
                patch.dict(sys.modules, {"imageio_ffmpeg": None}):
            self.assertIsNone(find_ffmpeg())

    def test_returns_none_when_nothing_found(self) -> None:
        with patch.object(env_check.shutil, "which", return_value=None), \
                patch.dict(sys.modules, {"imageio_ffmpeg": None}):
            self.assertIsNone(find_ffmpeg())


class FindFfprobeTests(EnvCheckBase):
    def test_prefers_path_lookup(self) -> None:
        with patch.object(env_check.shutil, "which", return_value="C:/tools/ffprobe.exe"):
            self.assertEqual(find_ffprobe(), "C:/tools/ffprobe.exe")

    def test_finds_winget_links_copy(self) -> None:
        expected = self.tool(self.winget_links / "ffprobe.exe")
        with patch.object(env_check.shutil, "which", return_value=None):
            self.assertEqual(find_ffprobe(), expected)

    def test_returns_none_when_missing(self) -> None:
        with patch.object(env_check.shutil, "which", return_value=None):
            self.assertIsNone(find_ffprobe())


class FindJsRuntimeTests(EnvCheckBase):
    def test_prefers_deno_over_node(self) -> None:
        def which(name: str) -> str | None:
            return {"deno": "C:/tools/deno.exe", "node": "C:/tools/node.exe"}.get(name)

        with patch.object(env_check.shutil, "which", side_effect=which):
            self.assertEqual(find_js_runtime(), ("deno", "C:/tools/deno.exe"))

    def test_falls_back_to_node(self) -> None:
        def which(name: str) -> str | None:
            return {"node": "C:/tools/node.exe"}.get(name)

        with patch.object(env_check.shutil, "which", side_effect=which):
            self.assertEqual(find_js_runtime(), ("node", "C:/tools/node.exe"))

    def test_returns_none_pair_when_missing(self) -> None:
        with patch.object(env_check.shutil, "which", return_value=None):
            self.assertEqual(find_js_runtime(), (None, None))


class CheckEnvironmentTests(EnvCheckBase):
    def setUp(self) -> None:
        super().setUp()
        self.version_stdout = "2025.06.25\n"

    def stub_finders(self, *, yt="C:/t/yt-dlp.exe", ffmpeg="C:/t/ffmpeg.exe",
                     ffprobe="C:/t/ffprobe.exe", js=("deno", "C:/t/deno.exe")) -> None:
        """把四个探测器都替换成固定返回值。"""
        for name, value in (("find_yt_dlp", yt), ("find_ffmpeg", ffmpeg),
                            ("find_ffprobe", ffprobe), ("find_js_runtime", js)):
            patcher = patch.object(env_check, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_all_tools_present(self) -> None:
        self.stub_finders()
        completed = CompletedProcess([], 0, stdout=self.version_stdout, stderr="")

        with patch.object(env_check.subprocess, "run", return_value=completed) as run:
            env = check_environment()

        self.assertIsInstance(env, EnvStatus)
        self.assertTrue(env.yt_dlp_found)
        self.assertEqual(env.yt_dlp_path, "C:/t/yt-dlp.exe")
        self.assertEqual(env.yt_dlp_version, "2025.06.25")
        self.assertTrue(env.ffmpeg_found)
        self.assertEqual(env.ffmpeg_path, "C:/t/ffmpeg.exe")
        self.assertTrue(env.ffprobe_found)
        self.assertEqual(env.ffprobe_path, "C:/t/ffprobe.exe")
        self.assertEqual(env.js_runtime, "deno")
        self.assertEqual(env.js_runtime_path, "C:/t/deno.exe")
        self.assertEqual(env.js_runtime_version, "2025.06.25")
        self.assertEqual(env.warnings, [])
        self.assertEqual(env.python_version.count("."), 2)
        # 每个工具各探测一次版本
        self.assertEqual(run.call_count, 4)

    def test_all_tools_missing_reports_warnings(self) -> None:
        self.stub_finders(yt=None, ffmpeg=None, ffprobe=None, js=(None, None))

        with patch.object(env_check.subprocess, "run") as run:
            env = check_environment()

        run.assert_not_called()
        self.assertFalse(env.yt_dlp_found)
        self.assertIsNone(env.yt_dlp_path)
        self.assertFalse(env.ffmpeg_found)
        self.assertIsNone(env.ffmpeg_path)
        self.assertFalse(env.ffprobe_found)
        self.assertIsNone(env.ffprobe_path)
        self.assertIsNone(env.js_runtime)
        self.assertIsNone(env.js_runtime_version)
        self.assertEqual(len(env.warnings), 4)
        joined = "\n".join(env.warnings)
        for name in ("yt-dlp", "ffmpeg", "ffprobe", "JavaScript 运行时（Deno 或 Node.js）"):
            self.assertIn(f"未找到 {name}", joined)

    def test_version_falls_back_to_stderr(self) -> None:
        self.stub_finders()
        completed = CompletedProcess([], 0, stdout="", stderr="deno 2.1.0\n")

        with patch.object(env_check.subprocess, "run", return_value=completed):
            env = check_environment()

        self.assertEqual(env.yt_dlp_version, "deno 2.1.0")

    def test_nonzero_exit_code_adds_warning(self) -> None:
        self.stub_finders()
        completed = CompletedProcess([], 1, stdout="", stderr="")

        with patch.object(env_check.subprocess, "run", return_value=completed):
            env = check_environment()

        self.assertIsNone(env.yt_dlp_version)
        self.assertTrue(env.yt_dlp_found)
        self.assertIn("无法读取 yt-dlp 版本，请检查程序能否运行。", env.warnings)

    def test_os_error_adds_warning(self) -> None:
        self.stub_finders()

        with patch.object(env_check.subprocess, "run", side_effect=OSError("无法执行")):
            env = check_environment()

        self.assertTrue(env.yt_dlp_found)
        self.assertIsNone(env.yt_dlp_version)
        self.assertIn("无法读取 yt-dlp 版本，请检查程序能否运行。", env.warnings)
        self.assertIn("无法读取 ffmpeg 版本，请检查程序能否运行。", env.warnings)
        self.assertIn("无法读取 ffprobe 版本，请检查程序能否运行。", env.warnings)

    def test_timeout_adds_warning(self) -> None:
        self.stub_finders()

        with patch.object(env_check.subprocess, "run",
                          side_effect=subprocess.TimeoutExpired(["deno", "--version"], 5)):
            env = check_environment()

        self.assertIn("无法读取 yt-dlp 版本，请检查程序能否运行。", env.warnings)

    def test_explicit_binary_overrides_finder(self) -> None:
        self.stub_finders(yt=None)
        completed = CompletedProcess([], 0, stdout=self.version_stdout, stderr="")
        bins = {"C:/x/yt-dlp.exe": "C:/x/yt-dlp.exe", "C:/x/ffmpeg.exe": "C:/x/ffmpeg.exe"}

        with patch.object(env_check.shutil, "which", side_effect=lambda name: bins.get(name)) as which, \
                patch.object(env_check.subprocess, "run", return_value=completed):
            env = check_environment(yt_dlp_bin="C:/x/yt-dlp.exe",
                                    ffmpeg_bin="C:/x/ffmpeg.exe")

        called = [call.args[0] for call in which.call_args_list]
        self.assertEqual(called, ["C:/x/yt-dlp.exe", "C:/x/ffmpeg.exe"])
        self.assertEqual(env.yt_dlp_path, "C:/x/yt-dlp.exe")
        self.assertEqual(env.ffmpeg_path, "C:/x/ffmpeg.exe")
        self.assertTrue(env.yt_dlp_found)
        self.assertTrue(env.ffmpeg_found)


class UpgradeYtDlpTests(EnvCheckBase):
    def setUp(self) -> None:
        super().setUp()
        self.stub = EnvStatus(python_version="3.13.0", yt_dlp_found=True,
                              yt_dlp_path="C:/t/yt-dlp.exe")
        self._env_patch2 = patch.object(env_check, "check_environment", return_value=self.stub)
        self._env_patch2.start()
        self.addCleanup(self._env_patch2.stop)

    def test_success(self) -> None:
        completed = CompletedProcess([], 0, stdout="Successfully installed\n", stderr="")

        with patch.object(env_check, "_run", return_value=completed) as run:
            result = upgrade_yt_dlp()

        self.assertTrue(result["ok"])
        self.assertEqual(result["message"], "yt-dlp 升级完成。")
        self.assertEqual(result["env"], self.stub.to_dict())
        args = run.call_args.args[0]
        self.assertEqual(args[:4], [sys.executable, "-m", "pip", "install"])
        self.assertIn("-U", args)
        self.assertIn("yt-dlp[default]", args)
        self.assertEqual(run.call_args.args[1], 300)

    def test_pip_failure(self) -> None:
        completed = CompletedProcess([], 1, stdout="", stderr="ERROR: no network\n")

        with patch.object(env_check, "_run", return_value=completed):
            result = upgrade_yt_dlp()

        self.assertFalse(result["ok"])
        self.assertIn("pip 退出码为 1", result["message"])
        self.assertEqual(result["env"], self.stub.to_dict())

    def test_timeout(self) -> None:
        with patch.object(env_check, "_run",
                          side_effect=subprocess.TimeoutExpired(["pip"], 300)):
            result = upgrade_yt_dlp()

        self.assertFalse(result["ok"])
        self.assertIn("超时", result["message"])

    def test_os_error(self) -> None:
        with patch.object(env_check, "_run", side_effect=OSError("无法启动 pip")):
            result = upgrade_yt_dlp()

        self.assertFalse(result["ok"])
        self.assertIn("运行 pip 升级 yt-dlp 失败", result["message"])


if __name__ == "__main__":
    unittest.main()
