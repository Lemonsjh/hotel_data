"""Exercise the console with in-memory status and temporary logs only."""
import re
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "OTA采集服务"))
import panel
import panel_common
import runner
import status_routes


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.client = panel.app.test_client()
        self.settings = {"tasks": {}, "meituan": {"enabled": True}, "ctrip": {"enabled": False}}
        self.state = {}
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(panel.app.extensions, scheduler_starts={}))
        stack.enter_context(patch.object(runner, "load_settings", return_value=self.settings))
        stack.enter_context(patch.object(runner, "reconcile_stale_run", return_value=self.state))
        stack.enter_context(patch.object(runner, "config_warnings", return_value=[]))
        stack.enter_context(patch.object(status_routes.ota_login_alerts, "load_alerts", return_value={}))
        for name in ("manual_scheduler_status", "price_scheduler_status", "reply_scheduler_status",
                     "promotion_scheduler_status"):
            stack.enter_context(patch.object(status_routes, name, return_value={}))

    def get(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_run_filter_excludes_older_failures_and_escapes_details(self):
        self.state.update(last_run_tasks=["meituan_business"], last_run_status="partial_failed", tasks={
            "meituan_business": {"status": "partial_failed", "error_summary": "<unexpected>"},
            "ctrip_business": {"status": "failed"},
        })
        html = self.get("/?partial=1")
        self.assertEqual(html.count("data-in-run"), 1)
        self.assertRegex(html, r'data-task="meituan_business"[^>]*data-in-run')
        self.assertIn('data-metric="failed">1</strong>', html)
        self.assertIn("&lt;unexpected&gt;", html)
        self.assertIn('data-task="ctrip_business"', html)

    def test_scheduler_and_ota_scope_controls_still_use_original_posts(self):
        with patch.object(status_routes, "manual_scheduler_status", return_value={
            "alive": True, "scheduler_status": "waiting", "next_run_at": "2099-05-01 05:00:00",
        }):
            html = self.get("/")
        self.assertIn('action="/scheduler/collection/stop"', html)
        self.assertIn('<h2>房型调价</h2>', html)
        self.assertIn('aria-label="开启房型调价"', html)
        self.assertIn('<time>2099-05-01 05:00:00</time>', html)
        for key in ("price", "reply", "promotion"):
            self.assertIn(f'action="/scheduler/{key}/start"', html)
        self.assertEqual(html.count('action="/config/ota-scope"'), 3)
        self.assertIn('<b>仅美团</b>', html)
        self.assertIn('action="/run/all"', html)
        self.assertNotIn('action="/run/stop"', html)

    def test_running_tasks_cannot_be_started_a_second_time(self):
        self.state.update(last_run_status="running", last_run_tasks=["meituan_business"])
        html = self.get("/")
        self.assertIn('action="/run/stop"', html)
        self.assertNotIn('action="/run/all"', html)
        buttons = re.findall(r'<button aria-label="运行[^>]*>', html)
        self.assertEqual(len(buttons), len(runner.TASKS))
        self.assertTrue(all("disabled" in button for button in buttons))

    def test_one_start_waits_for_publication_and_one_stop_waits_for_exit(self):
        for key, name in [("collection", "manual"), ("price", "price"),
                          ("reply", "reply"), ("promotion", "promotion")]:
            with self.subTest(key=key), ExitStack() as stack:
                stack.enter_context(patch.object(runner, "save_json"))
                launch = stack.enter_context(patch.object(status_routes, f"start_{name}_scheduler"))
                info = {"alive": False, "scheduler_status": "stopped"}
                stack.enter_context(patch.object(status_routes, f"{name}_scheduler_status", return_value=info))
                if key == "collection":
                    stack.enter_context(patch.object(status_routes, "request_manual_scheduler_stop"))
                else:
                    stack.enter_context(patch.object(status_routes, f"{key.upper()}_STOP_PATH"))
                url = f"/scheduler/{key}"
                response = self.client.post(url + "/start", follow_redirects=True)
                html = response.get_data(as_text=True)
                self.assertIn('data-refresh-ms="750"', html)
                self.assertRegex(html, r'aria-checked="true"\s+disabled aria-busy="true"')
                self.assertIn("正在启动", html)
                self.client.post(url + "/start")
                launch.assert_called_once()
                info.update(alive=True, scheduler_status="waiting")
                html = self.get("/?partial=1")
                self.assertIn('data-refresh-ms="15000"', html)
                self.assertIn(f'action="{url}/stop"', html)
                self.assertNotIn("正在启动", html)
                info.update(scheduler_status="stopping")
                html = self.client.post(url + "/stop", follow_redirects=True).get_data(as_text=True)
                self.assertIn('data-refresh-ms="2000"', html)
                self.assertRegex(html, r'aria-checked="false"\s+disabled aria-busy="true"')
                self.assertIn("正在暂停", html)
                info.update(alive=False, scheduler_status="stopped")
                html = self.get("/?partial=1")
                self.assertIn(f'action="{url}/start"', html)
                self.assertNotIn('aria-busy="true"', html)
                self.assertIn('data-refresh-ms="0"', html)

    def test_start_timeout_allows_manual_retry_without_automatic_relaunch(self):
        with patch.object(runner, "save_json"), patch.object(status_routes, "start_reply_scheduler") as launch, \
                patch.object(panel_common, "monotonic", return_value=100) as clock:
            self.client.post("/scheduler/reply/start")
            clock.return_value += 16
            html = self.get("/?partial=1")
            self.assertIn("启动超时，请查看日志", html)
            self.assertNotIn('aria-busy="true"', html)
            launch.assert_called_once()
            self.client.post("/scheduler/reply/start")
            self.assertEqual(launch.call_count, 2)

    def test_log_links_preserve_special_characters(self):
        with tempfile.TemporaryDirectory(dir=runner.PROJECT_ROOT) as folder, patch.object(runner, "LOG_DIR", Path(folder).resolve()):
            path = Path(folder) / "测试 + A&B #1.log"
            path.write_text("<sample>", encoding="utf-8")
            self.state["tasks"] = {"meituan_business": {"log_path": str(path)}}
            for url in ("/", "/logs"):
                link = re.search(r"""href=["'](/log\?path=[^"']+)""", self.get(url))
                self.assertIsNotNone(link)
                detail = self.get(link.group(1))
                self.assertIn("&lt;sample&gt;", detail)
                self.assertIn("data-copy-log", detail)

    def test_segmented_ring_and_sidebar_consistency(self):
        self.state.update(
            last_run_tasks=["meituan_business", "ctrip_business"],
            last_run_status="partial_failed",
            tasks={
                "meituan_business": {"status": "success"},
                "ctrip_business": {"status": "failed"},
            },
        )
        index_html = self.get("/")
        self.assertIn('class="ring has-failed"', index_html)
        self.assertIn("--success-end: 50.0%", index_html)
        self.assertIn('id="program-update"', index_html)
        config_html = self.get("/config")
        self.assertIn('id="program-update"', config_html)
        self.assertIn("data-task-group='meituan'", config_html)
        self.assertIn("data-task-group='ctrip'", config_html)
        self.assertIn("data-task-group='pms'", config_html)
        self.assertIn("data-group-toggle='all'", config_html)
        self.assertIn("data-group-toggle='none'", config_html)
        logs_html = self.get("/logs")
        self.assertIn('id="program-update"', logs_html)
        self.assertIn("data-platform-filter='meituan'", logs_html)
