import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "OTA采集服务"))
import panel
import status_routes


class OtaLoginAlertPanelTests(unittest.TestCase):
    def render_status(self, alerts):
        with (
            patch.object(panel.runner, "load_settings", return_value={}),
            patch.object(panel.runner, "reconcile_stale_run", return_value={}),
            patch.object(panel.runner, "config_warnings", return_value=[]),
            patch.object(status_routes, "manual_scheduler_status", return_value={}),
            patch.object(status_routes, "price_scheduler_status", return_value={}),
            patch.object(status_routes, "reply_scheduler_status", return_value={}),
            patch.object(status_routes, "promotion_scheduler_status", return_value={}),
            patch.object(status_routes.ota_login_alerts, "load_alerts", return_value=alerts),
        ):
            response = panel.app.test_client().get("/?partial=1")
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_no_alert_card_when_sessions_are_healthy(self):
        html = self.render_status({})
        self.assertNotIn("ota-login-alert-card", html)

    def test_promotion_and_main_sessions_share_meituan_button(self):
        html = self.render_status({
            "meituan": "2026-12-03 10:30:00",
            "meituan_promotion": "2026-12-03 10:31:00",
            "ctrip": "2026-12-03 10:32:00",
        })
        self.assertIn("美团 OTA 登录已失效", html)
        self.assertIn("推广通也需要重新登录", html)
        self.assertIn("携程 OTA 登录已失效", html)
        self.assertEqual(html.count('href="/config#config-meituan"'), 1)
        self.assertEqual(html.count('href="/config#config-ctrip"'), 1)
        self.assertIn('data-refresh-ms="15000"', html)

    def test_promotion_only_alert_names_the_affected_session(self):
        html = self.render_status({"meituan_promotion": "2026-12-03 10:30:00"})
        self.assertIn("美团推广通需要重新登录", html)
        self.assertIn('href="/config#config-meituan"', html)
        self.assertNotIn("美团 OTA 登录已失效", html)
        self.assertNotIn('href="/config#config-ctrip"', html)

    def test_config_has_both_login_targets(self):
        with patch.object(panel.runner, "load_settings", return_value={}):
            response = panel.app.test_client().get("/config")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('id="config-meituan"', html)
        self.assertIn('id="config-ctrip"', html)

    def test_non_status_page_also_displays_active_ota_login_alerts(self):
        with (
            patch.object(panel.runner, "load_settings", return_value={}),
            patch.object(status_routes.ota_login_alerts, "load_alerts", return_value={"ctrip": "2026-12-20 17:40:00"}),
        ):
            response = panel.app.test_client().get("/config")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("携程 OTA 登录已失效", html)
