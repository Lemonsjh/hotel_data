from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "OTA采集服务"))
import ota_login_alerts as alerts
import runner


class OtaLoginAlertTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "config" / "settings.json"
        config = patch.object(runner, "CONFIG_PATH", path)
        config.start()
        self.addCleanup(config.stop)
        self.settings = {
            "hotel": {"hotel_id": "first"}, "mysql": {"database": "hotel_first"},
            "meituan": {"me_cookie": "fake-main", "eb_cookie": "fake-eb", "promotion_cookie": "fake-promo"},
            "ctrip": {"cookie": "fake-ctrip"},
        }
        self.save_settings(self.settings)

    def save_settings(self, settings):
        runner.save_json(runner.CONFIG_PATH, settings)

    def report(self, task, output="", *, return_code=1, settings=None, started=None):
        platform = task.split("_", 1)[0]
        alerts.record_task_result(settings or self.settings, platform, task, return_code, output,
                                  started if started is not None else time.time_ns())

    def test_confirmed_failures_are_scoped_to_hotel_and_platform(self):
        self.report("meituan_business", "RuntimeError: OTA_AUTH_REQUIRED[meituan]: login page")
        self.report("ctrip_order_detail", "RuntimeError: OTA_AUTH_REQUIRED[ctrip]: login page")
        self.assertEqual(set(alerts.load_alerts(self.settings)), {"meituan", "ctrip"})
        self.assertNotIn("fake-", alerts.state_path().read_text(encoding="utf-8"))

        other = deepcopy(self.settings)
        other["hotel"]["hotel_id"] = "second"
        self.assertEqual(alerts.load_alerts(other), {})
        other = deepcopy(self.settings)
        other["ctrip"]["enabled"] = False
        self.assertEqual(set(alerts.load_alerts(other)), {"meituan"})

    def test_generic_and_unrelated_errors_stay_with_the_task(self):
        for output in ("RuntimeError: timeout", "RuntimeError: 安全验证", "RuntimeError: HTTP 403",
                       "debug text OTA_AUTH_REQUIRED[meituan]: unrelated data",
                       "RuntimeError: OTA_AUTH_REQUIRED[ctrip]: wrong platform"):
            self.report("meituan_business", output)
        self.assertEqual(alerts.load_alerts(self.settings), {})

    def test_only_the_matching_successful_task_clears_its_alert(self):
        for task in ("meituan_order_detail", "meituan_business"):
            self.report(task, "RuntimeError: OTA_AUTH_REQUIRED[meituan]: login page")
        self.report("meituan_review", return_code=0)
        self.report("meituan_order_detail", return_code=0)
        self.assertIn("meituan", alerts.load_alerts(self.settings))
        self.report("meituan_business", return_code=0)
        self.assertEqual(alerts.load_alerts(self.settings), {})

    def test_main_login_and_cooldown_skip_leave_the_promotion_alert(self):
        self.report("meituan_business", "RuntimeError: OTA_AUTH_REQUIRED[meituan]: login page")
        self.report("meituan_promotion_performance", "RuntimeError: OTA_AUTH_REQUIRED[meituan_promotion]: login page")
        alerts.record_verified_login(self.settings, "meituan")
        self.report("meituan_promotion_performance", "promotion performance skipped: daily cooldown active", return_code=0)
        self.assertEqual(set(alerts.load_alerts(self.settings)), {"meituan_promotion"})
        alerts.record_verified_login(self.settings, "meituan_promotion")
        self.assertEqual(alerts.load_alerts(self.settings), {})

    def test_in_flight_failures_do_not_reopen_a_verified_login(self):
        output = "RuntimeError: OTA_AUTH_REQUIRED[ctrip]: login page"
        with patch.object(alerts.time, "time_ns", return_value=100):
            alerts.record_verified_login(self.settings, "ctrip")
        self.report("ctrip_order_detail", output, started=99)
        self.assertEqual(alerts.load_alerts(self.settings), {})

        new_settings = deepcopy(self.settings)
        new_settings["ctrip"]["cookie"] = "updated-ctrip"
        self.save_settings(new_settings)
        self.report("ctrip_order_detail", output)
        self.assertEqual(alerts.load_alerts(new_settings), {})
        self.report("ctrip_order_detail", output, settings=new_settings)
        self.assertIn("ctrip", alerts.load_alerts(new_settings))

    def test_unexpected_local_state_entries_can_be_ignored(self):
        runner.save_json(alerts.state_path(), {
            "meituan": None, "ctrip": {"hotel": ["first", "hotel_first"], "verified_at": 0, "failures": []},
        })
        self.assertEqual(alerts.load_alerts(self.settings), {})
        self.report("ctrip_order_detail", "RuntimeError: OTA_AUTH_REQUIRED[ctrip]: login page")
        self.assertIn("ctrip", alerts.load_alerts(self.settings))

    def test_invalid_configuration_during_collection_cannot_interrupt_alert_cleanup(self):
        self.report("meituan_business", "RuntimeError: OTA_AUTH_REQUIRED[meituan]: login page")
        self.save_settings({"hotel": "invalid"})
        with patch("builtins.print"):
            self.report("meituan_business", return_code=0)
        self.assertIn("meituan", alerts.load_alerts(self.settings))

    def test_video_and_promotion_status_cooldown_skips_preserve_alerts(self):
        self.report("meituan_video_upload_status", "RuntimeError: OTA_AUTH_REQUIRED[meituan]: login page")
        self.report("meituan_promotion_status", "RuntimeError: OTA_AUTH_REQUIRED[meituan]: login page")
        self.report("meituan_video_upload_status", "video upload status skipped: cooldown active; reason=failure", return_code=0)
        self.report("meituan_promotion_status", "promotion status skipped: cooldown active; reason=failure", return_code=0)
        self.assertEqual(set(alerts.load_alerts(self.settings)), {"meituan"})

    def test_updating_credentials_hides_stale_alert_immediately(self):
        self.report("meituan_business", "RuntimeError: OTA_AUTH_REQUIRED[meituan]: login page")
        self.report("ctrip_business", "RuntimeError: OTA_AUTH_REQUIRED[ctrip]: login page")
        self.assertEqual(set(alerts.load_alerts(self.settings)), {"meituan", "ctrip"})
        updated = deepcopy(self.settings)
        updated["meituan"]["eb_cookie"] = "fresh-eb"
        self.assertEqual(set(alerts.load_alerts(updated)), {"ctrip"})
        self.assertNotIn("fake-", alerts.state_path().read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
