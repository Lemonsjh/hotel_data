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
import runner
import status_routes


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.client = panel.app.test_client()
        self.settings = {"tasks": {}, "meituan": {"enabled": True}, "ctrip": {"enabled": False}}
        self.state = {}
        stack = ExitStack()
        self.addCleanup(stack.close)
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

    def test_log_links_preserve_special_characters(self):
        with tempfile.TemporaryDirectory(dir=runner.PROJECT_ROOT) as folder, patch.object(runner, "LOG_DIR", Path(folder).resolve()):
            path = Path(folder) / "测试 + A&B #1.log"
            path.write_text("<sample>", encoding="utf-8")
            self.state["tasks"] = {"meituan_business": {"log_path": str(path)}}
            for url in ("/", "/logs"):
                link = re.search(r"""href=["'](/log\?path=[^"']+)""", self.get(url))
                self.assertIsNotNone(link)
                self.assertIn("&lt;sample&gt;", self.get(link.group(1)))
