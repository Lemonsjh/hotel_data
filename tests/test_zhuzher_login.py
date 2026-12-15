import sys
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "OTA采集服务"))
import local_reset
import panel
import platform_login as login
import runner
from zhuzher_pms import manual_login as zz


class ZhuzherLoginTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "settings.json"
        self.enterContext(patch.object(runner, "CONFIG_PATH", path))
        self.enterContext(patch.object(login, "STATE_DIR", path.parent))
        runner.save_json(path, local_reset.default_settings())

    def test_scheduler_timeout(self):
        for config in ({}, {"timeout_seconds": ""}, {"timeout_seconds": 240}):
            with self.subTest(config=config):
                self.assertEqual(runner.task_timeout({"zhuzher": config}, "zhuzher"),
                                 config.get("timeout_seconds") or 120)

    def test_login_waits_for_target_confirmation(self):
        client = panel.app.test_client()
        with patch.object(login, "start") as start:
            response = client.post("/platform-login/zhuzher", data={
                "pms_provider": "zhuzher", "task.pms_fetch": "on", "login_mode": "switch"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(start.call_args.args[0], "zhuzher")
        self.assertTrue(start.call_args.kwargs["switch_account"])
        settings = runner.load_settings()
        self.assertEqual(settings["pms"]["provider"], "zhuzher")
        self.assertTrue(settings["zhuzher"]["enabled"])
        self.assertFalse(settings["xuanzhu"]["enabled"])
        self.assertNotIn("pms_fetch", runner.enabled_tasks(settings))
        self.assertEqual(runner.task_specs("pms_fetch", settings),
                         [("zhuzher", "collector.py", []), ("zhuzher", "daily_report.py", []),
                          ("zhuzher", "room_performance_report.py", []), ("zhuzher", "monthly_report.py", []),
                          ("zhuzher", "classification_report.py", []), ("zhuzher", "booking_report.py", []),
                          ("zhuzher", "revenue_report.py", []), ("zhuzher", "guest_report.py", [])])
        self.assertIn("保存配置", runner.task_unavailable_reason("pms_fetch", "pms", settings))
        settings["zhuzher"]["hotel_code"] = "123"
        runner.save_json(runner.CONFIG_PATH, settings)
        response = client.post("/config", data={"pms_provider": "zhuzher", "task.pms_fetch": "on",
                                               "hotel.hotel_id": "test", "mysql.database": "hotel_test"})
        self.assertEqual(response.status_code, 302)
        settings = runner.load_settings()
        self.assertIn("pms_fetch", runner.enabled_tasks(settings))
        settings["mysql"]["database"] = "other"
        self.assertNotIn("pms_fetch", runner.enabled_tasks(settings))
        html = client.get("/config").get_data(as_text=True)
        self.assertIn("value='zhuzher' selected", html)
        self.assertIn("formaction='/platform-login/zhuzher'", html)
        self.assertIn("formaction='/platform-login/zhuzher/cancel'", html)

    def test_only_front_desk_after_shift_selection_is_accepted(self):
        page = MagicMock(frames=[1, 2, 3])
        page.locator.return_value.count.return_value = 0
        for page.url in (zz.LOGIN_URL, zz.LOGIN_URL + "vipgainHotelShift.html",
                         "https://example.org/rt_index.html", zz.HOME_URL + ".other"):
            self.assertFalse(zz.at_front_desk(page))
        page.url = zz.HOME_URL + "?view=day"
        self.assertTrue(zz.at_front_desk(page))
        page.locator.return_value.count.return_value = 1
        self.assertFalse(zz.at_front_desk(page))
        self.assertEqual(login.initial_login_url("zhuzher", False), zz.LOGIN_URL)

    def test_empty_session_does_not_replace_previous_cookie(self):
        context = MagicMock()
        context.cookies.return_value = [{"name": "test", "value": "private-example"}]
        identity = {"hotel_code": "1234", "hotel_name": "示例宾馆"}
        login.save_cookies("zhuzher", context, identity=identity, verified_cookie="test=private-example")
        self.assertEqual(runner.load_settings()["zhuzher"]["hotel_code"], "1234")
        with self.assertRaisesRegex(RuntimeError, "会话已变化"):
            login.save_cookies("zhuzher", context, identity=identity, verified_cookie="test=other")
        context.cookies.assert_any_call([zz.HOME_URL])
        context.cookies.return_value = []
        with self.assertRaisesRegex(RuntimeError, "未返回登录会话"):
            login.save_cookies("zhuzher", context)
        self.assertEqual(runner.load_settings()["zhuzher"]["cookie"], "test=private-example")
        html = panel.app.test_client().get("/config").get_data(as_text=True)
        self.assertNotIn("private-example", html)
        self.assertIn("示例宾馆", html)

    def test_identity_from_front_desk_footer(self):
        with patch.object(zz.requests, "get") as get:
            response = get.return_value
            response.status_code = 200
            response.content = '<span>酒店编号：1234&ensp;</span>\n<div class="f-l"> 示例宾馆 </div>'.encode()
            self.assertEqual(zz.hotel_identity("test=value"), {"hotel_code": "1234", "hotel_name": "示例宾馆"})
            response.content = b'<input id="uname">'
            with self.assertRaisesRegex(RuntimeError, "未返回门店"):
                zz.hotel_identity("test=value")

    def test_restore_only_valid_matching_session(self):
        ctx = MagicMock()
        cfg = {"hotel_code": "101", "cookie": "test=a=b; other=2"}
        with patch.object(zz, "hotel_identity") as verify:
            self.assertFalse(zz.restore_session(ctx, {}))
            verify.assert_not_called()
            verify.side_effect = zz.LoginRequired()
            self.assertFalse(zz.restore_session(ctx, cfg))
            verify.side_effect = RuntimeError("网络异常")
            with self.assertRaisesRegex(RuntimeError, "网络异常"):
                zz.restore_session(ctx, cfg)
            verify.side_effect = None
            verify.return_value = {"hotel_code": "102"}
            self.assertFalse(zz.restore_session(ctx, cfg))
            ctx.add_cookies.assert_not_called()
            verify.return_value = {"hotel_code": "101"}
            self.assertTrue(zz.restore_session(ctx, cfg))
            ctx.add_cookies.assert_called_once_with([
                dict(name="test", value="a=b", url=zz.LOGIN_URL, secure=True),
                dict(name="other", value="2", url=zz.LOGIN_URL, secure=True),
            ])

    def test_report_session_stays_on_report_host(self):
        ctx = MagicMock()
        cfg = {"hotel_code": "101", "cookie": "sid=front", "report_cookie": "sid=report"}
        with patch.object(zz, "hotel_identity", return_value={"hotel_code": "101"}):
            self.assertTrue(zz.restore_session(ctx, cfg))
        self.assertEqual([(item["url"], item["value"]) for item in ctx.add_cookies.call_args.args[0]],
                         [(zz.LOGIN_URL, "front"), (zz.REPORT_URL, "report")])
        response = ctx.request.get.return_value
        response.url = zz.REPORT_URL + "creportCenter.html"
        response.text.return_value = "报表中心"
        self.assertTrue(zz.open_reports(ctx))
        response.url = zz.LOGIN_URL
        self.assertFalse(zz.open_reports(ctx))

    def test_switch_opens_login_without_restoring_session(self):
        with (patch.object(login, "sync_playwright") as playwright,
              patch.object(login, "stop_profile_edge_processes"),
              patch.object(zz, "restore_session") as restore,
              patch.object(login, "navigate", side_effect=login.LoginCancelled("取消")) as navigate):
            ctx = playwright.return_value.__enter__.return_value.chromium.launch_persistent_context.return_value
            self.assertEqual(login.run("zhuzher", switch_account=True), 1)
            ctx.clear_cookies.assert_called_once()
            restore.assert_not_called()
            self.assertEqual(navigate.call_args.args[1], zz.LOGIN_URL)
