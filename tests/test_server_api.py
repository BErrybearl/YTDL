"""REST / SSE 集成测试：真实起本地服务，随机端口 + 临时状态目录。

服务由 ``create_server(port=0, state_dir=tmp, runner_factory=假 runner)`` 启动，
不调用 yt-dlp、不联网，所有数据都写在临时 YTDL_HOME 下。
"""

import http.client
import json
import os
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ytdl import config as config_module
from ytdl.contracts import AppConfig, HistoryRecord, get_state_dir
from ytdl.server import create_server


class ServerApiTests(unittest.TestCase):
    # 暂停/取消后工作线程的收尾日志，可能是两个分支之一。
    STOP_LOG_TEXTS = ("任务已停止，等待用户操作", "服务停止，任务已暂停")
    def setUp(self):
        # 临时目录名带中文与空格，验证路径兼容性。
        tmp = self.enterContext(TemporaryDirectory(prefix="YTDL 接口 测试 "))
        self.enterContext(patch.dict(os.environ, {"YTDL_HOME": tmp}))
        self.state_dir = get_state_dir()
        self.download_dir = self.state_dir / "下载 目录"
        self.download_dir.mkdir(parents=True)
        # 先写入配置，保证下载目录落在临时目录内（文件预览依赖允许目录）。
        config_module.save_config(
            AppConfig(download_dir=str(self.download_dir), concurrency=2),
            self.state_dir,
        )

        self.release = threading.Event()
        self.started = threading.Event()
        self.runner_calls: list[list[str]] = []

        def runner_factory(cmd, on_line, cancel_event):
            """假 runner：阻塞到放行或被取消，不产生任何真实下载。"""
            self.runner_calls.append(list(cmd))
            self.started.set()
            on_line("模拟 下载 开始")
            while not cancel_event.is_set() and not self.release.wait(0.02):
                pass
            return 1 if cancel_event.is_set() else 0

        self.server, self.ctx = create_server(
            host="127.0.0.1",
            port=0,
            state_dir=self.state_dir,
            runner_factory=runner_factory,
        )
        self.port = self.ctx.port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self) -> None:
        self.ctx.stopping.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    # ------------------------------------------------------------ 测试工具

    def request(self, method: str, path: str, body=None, headers=None):
        """发一次 HTTP 请求，返回 (状态码, 响应头字典, 原始字节)。"""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            data = None
            merged = dict(headers or {})
            if body is not None:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                merged["Content-Type"] = "application/json; charset=utf-8"
            conn.request(method, path, body=data, headers=merged)
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def json_request(self, method: str, path: str, body=None):
        status, _headers, payload = self.request(method, path, body)
        data = json.loads(payload.decode("utf-8")) if payload else {}
        return status, data

    def wait_api(self, predicate, message: str, timeout: float = 10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.05)
        self.fail(f"等待超时：{message}")

    def get_tasks(self) -> list[dict]:
        status, data = self.json_request("GET", "/api/tasks")
        self.assertEqual(status, 200)
        return data["tasks"]

    def wait_task_status(self, task_id: str, expected: str) -> dict:
        return self.wait_api(
            lambda: next(
                (t for t in self.get_tasks() if t["id"] == task_id and t["status"] == expected),
                None,
            ),
            f"任务 {task_id} 状态应为 {expected}",
        )

    def wait_log(self, task_id: str, text) -> None:
        """等待日志出现指定文本；text 可以是字符串或候选文本元组。"""
        texts = (text,) if isinstance(text, str) else tuple(text)

        def check():
            status, data = self.json_request("GET", f"/api/tasks/{task_id}/logs")
            return status == 200 and any(
                any(candidate in line for candidate in texts) for line in data["lines"]
            )

        self.wait_api(check, f"日志应包含：{text}")

    # ------------------------------------------------------------ 用例

    def test_health_and_settings(self):
        status, data = self.json_request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["port"], self.port)
        self.assertEqual(Path(data["state_dir"]).resolve(), self.state_dir.resolve())
        self.assertIn("yt_dlp_found", data["env"])
        self.assertIn("total", data["queue"])

        status, data = self.json_request("GET", "/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(data["config"]["download_dir"], str(self.download_dir))
        self.assertFalse(data["cookies_file_exists"])

        status, data = self.json_request("PUT", "/api/settings", {"concurrency": 3})
        self.assertEqual((status, data["config"]["concurrency"]), (200, 3))
        status, data = self.json_request("GET", "/api/settings")
        self.assertEqual(data["config"]["concurrency"], 3)

        status, data = self.json_request("PUT", "/api/settings", {"concurrency": 99})
        self.assertEqual((status, data["code"]), (400, "BAD_CONCURRENCY"))

    def test_presets_and_template_preview(self):
        status, data = self.json_request("GET", "/api/presets")
        self.assertEqual(status, 200)
        self.assertIn("video_1080p_mp4", [item["id"] for item in data["presets"]])

        custom = {
            "id": "custom_test",
            "name": "自定义 预设",
            "description": "测试用",
            "options": {"mode": "audio", "audio_format": "m4a"},
        }
        status, data = self.json_request("POST", "/api/presets", custom)
        self.assertEqual(status, 200)
        self.assertFalse(data["preset"]["builtin"])
        self.assertEqual(data["preset"]["options"]["mode"], "audio")

        status, data = self.json_request("GET", "/api/presets")
        self.assertIn("custom_test", [item["id"] for item in data["presets"]])

        status, data = self.json_request("DELETE", "/api/presets/custom_test")
        self.assertEqual((status, data["ok"]), (200, True))
        status, data = self.json_request("DELETE", "/api/presets/custom_test")
        self.assertEqual((status, data["code"]), (404, "PRESET_NOT_FOUND"))
        status, data = self.json_request("DELETE", "/api/presets/video_1080p_mp4")
        self.assertEqual((status, data["code"]), (400, "BUILTIN_PRESET"))

        status, data = self.json_request(
            "POST", "/api/templates/preview", {"template": "%(title)s [%(id)s].%(ext)s"}
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["valid"])
        self.assertIn("demo123", data["preview"])
        self.assertTrue(data["preview"].endswith(".mp4"))

        status, data = self.json_request(
            "POST", "/api/templates/preview", {"template": "../%(title)s.%(ext)s"}
        )
        self.assertEqual(status, 200)
        self.assertFalse(data["valid"])
        self.assertTrue(data["message"])

    def test_tasks_enqueue_and_control(self):
        item = {
            "url": "https://example.invalid/watch?v=abc",
            "title": "接口 任务",
            "video_id": "abc",
            "duration": 90,
            "options": {"mode": "video", "container": "mp4"},
        }
        status, data = self.json_request("POST", "/api/tasks", {"items": [item]})
        self.assertEqual(status, 200)
        self.assertEqual(len(data["created"]), 1)
        self.assertEqual(data["duplicates"], [])
        task = data["created"][0]
        self.assertIn(task["status"], {"queued", "running"})

        self.wait_task_status(task["id"], "running")
        status, data = self.json_request("GET", "/api/tasks")
        self.assertEqual(len(data["tasks"]), 1)
        self.assertEqual(data["summary"]["total"], 1)

        self.wait_log(task["id"], "模拟 下载 开始")
        status, data = self.json_request("GET", f"/api/tasks/{task['id']}/logs")
        self.assertEqual(data["task_id"], task["id"])
        self.assertTrue(any(line.startswith("[cmd]") for line in data["lines"]))

        status, data = self.json_request("POST", f"/api/tasks/{task['id']}/pause")
        self.assertEqual((status, data["ok"], data["task"]["status"]), (200, True, "paused"))
        self.wait_log(task["id"], self.STOP_LOG_TEXTS)

        status, data = self.json_request("POST", f"/api/tasks/{task['id']}/resume")
        self.assertEqual((status, data["ok"]), (200, True))
        self.wait_task_status(task["id"], "running")
        self.release.set()
        self.wait_task_status(task["id"], "completed")

        status, data = self.json_request("POST", "/api/queue/concurrency", {"concurrency": 4})
        self.assertEqual((status, data["concurrency"]), (200, 4))
        status, data = self.json_request("POST", "/api/queue/concurrency", {"concurrency": 0})
        self.assertEqual((status, data["code"]), (400, "BAD_CONCURRENCY"))

        status, data = self.json_request("POST", "/api/queue/pause-all")
        self.assertTrue(data["summary"]["paused_all"])
        status, data = self.json_request("POST", "/api/queue/resume-all")
        self.assertFalse(data["summary"]["paused_all"])

        # 非运行中的任务可以删除；删除后按契约返回 404。
        status, data = self.json_request("DELETE", f"/api/tasks/{task['id']}")
        self.assertEqual((status, data["ok"]), (200, True))
        status, data = self.json_request("DELETE", f"/api/tasks/{task['id']}")
        self.assertEqual((status, data["code"]), (404, "TASK_NOT_FOUND"))

        # 取消第二个任务后清理已完成/已取消项。
        self.release.clear()
        status, data = self.json_request("POST", "/api/tasks", {"items": [{
            **item,
            "url": "https://example.invalid/watch?v=def",
            "video_id": "def",
        }]})
        self.assertEqual(status, 200)
        second = data["created"][0]
        self.wait_task_status(second["id"], "running")
        status, data = self.json_request("POST", f"/api/tasks/{second['id']}/cancel")
        self.assertEqual((status, data["ok"], data["task"]["status"]), (200, True, "cancelled"))
        self.wait_log(second["id"], self.STOP_LOG_TEXTS)
        status, data = self.json_request("POST", "/api/queue/clear-finished")
        self.assertEqual((status, data["removed"]), (200, 1))
        self.assertEqual(self.get_tasks(), [])

    def test_cookies_upload_and_delete(self):
        content = "# Netscape HTTP Cookie File\n.example.invalid\tTRUE\t/\tFALSE\t0\tk\tv\n"
        status, data = self.json_request("POST", "/api/cookies/upload", {"content": content})
        self.assertEqual((status, data["ok"]), (200, True))
        cookies_file = self.state_dir / "cookies.txt"
        self.assertEqual(cookies_file.read_text(encoding="utf-8"), content)

        status, data = self.json_request("GET", "/api/settings")
        self.assertTrue(data["cookies_file_exists"])

        status, data = self.json_request("DELETE", "/api/cookies")
        self.assertEqual((status, data["ok"]), (200, True))
        self.assertFalse(cookies_file.exists())

        status, data = self.json_request("POST", "/api/cookies/upload", {"content": "   "})
        self.assertEqual((status, data["code"]), (400, "BAD_REQUEST"))

    def test_history_search_preview_and_delete(self):
        video_file = self.download_dir / "预览 视频.mp4"
        video_file.write_bytes(b"0123456789")
        audio_file = self.download_dir / "预览 音频.mp3"
        audio_file.write_bytes(b"abcdef")
        outside_file = self.state_dir / "外部 文件.mp4"
        outside_file.write_bytes(b"zzz")

        records = [
            HistoryRecord(
                id="h1", task_id="t1", url="https://example.invalid/a", title="讲座 一",
                video_id="a", media_key="k1", media_type="video", container="mp4",
                file_path=str(video_file), file_size=10,
                completed_at="2026-01-01T00:00:00Z",
            ),
            HistoryRecord(
                id="h2", task_id="t2", url="https://example.invalid/b", title="讲座 音频",
                video_id="b", media_key="k2", media_type="audio", container="mp3",
                file_path=str(audio_file), file_size=6,
                completed_at="2026-01-02T00:00:00Z",
            ),
            HistoryRecord(
                id="h3", task_id="t3", url="https://example.invalid/c", title="外部 文件",
                video_id="c", media_key="k3", media_type="video", container="mp4",
                file_path=str(outside_file), file_size=3,
                completed_at="2026-01-03T00:00:00Z",
            ),
        ]
        for record in records:
            self.ctx.db.add_history(record)

        status, data = self.json_request("GET", "/api/history?q=%E8%AE%B2%E5%BA%A7")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 2)
        self.assertEqual([item["id"] for item in data["items"]], ["h2", "h1"])

        status, data = self.json_request("GET", "/api/history?media_type=audio")
        self.assertEqual((data["total"], [item["id"] for item in data["items"]]), (1, ["h2"]))

        status, data = self.json_request("GET", "/api/history?limit=1&offset=1")
        self.assertEqual((data["total"], len(data["items"])), (3, 1))

        # 完整预览
        status, headers, payload = self.request("GET", "/api/files/h1/preview")
        self.assertEqual(status, 200)
        self.assertEqual(payload, b"0123456789")
        self.assertEqual(headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(headers.get("Content-Type"), "video/mp4")

        # Range 请求返回 206 与正确片段
        status, headers, payload = self.request(
            "GET", "/api/files/h1/preview", headers={"Range": "bytes=2-5"}
        )
        self.assertEqual(status, 206)
        self.assertEqual(headers.get("Content-Range"), "bytes 2-5/10")
        self.assertEqual(headers.get("Content-Length"), "4")
        self.assertEqual(payload, b"2345")

        status, headers, payload = self.request(
            "GET", "/api/files/h1/preview", headers={"Range": "bytes=8-"}
        )
        self.assertEqual((status, payload), (206, b"89"))

        # 下载目录之外的文件拒绝预览
        status, data = self.json_request("GET", "/api/files/h3/preview")
        self.assertEqual((status, data["code"]), (403, "FILE_NOT_ALLOWED"))

        # 删除历史并连带删除磁盘文件
        status, data = self.json_request("DELETE", "/api/history/h1?delete_file=1")
        self.assertEqual((status, data["ok"], data["file_deleted"]), (200, True, True))
        self.assertFalse(video_file.exists())
        self.assertIsNone(self.ctx.db.get_history("h1"))

        status, data = self.json_request("DELETE", "/api/history/h1")
        self.assertEqual((status, data["code"]), (404, "HISTORY_NOT_FOUND"))

        status, data = self.json_request("GET", "/api/not-exist")
        self.assertEqual((status, data["code"]), (404, "NOT_FOUND"))

    def test_events_snapshot_first_frame(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", "/api/events")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertTrue(response.getheader("Content-Type").startswith("text/event-stream"))
            event_line = response.readline().decode("utf-8").strip()
            data_line = response.readline().decode("utf-8").strip()
        finally:
            conn.close()

        self.assertEqual(event_line, "event: snapshot")
        self.assertTrue(data_line.startswith("data: "))
        payload = json.loads(data_line[len("data: "):])
        self.assertEqual(payload["type"], "snapshot")
        self.assertIsInstance(payload["payload"]["tasks"], list)
        self.assertIn("summary", payload["payload"])
        self.assertIsInstance(payload["payload"]["paused_all"], bool)


if __name__ == "__main__":
    unittest.main()
