from datetime import date
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "美团OTA数据采集代码"), str(ROOT / "携程OTA数据采集代码")]

import bussiness_data
import ctrip_flow_conversion_data
import meituan_order_detail_data
from meituan_login_detection import check_promotion_login


class OtaLoginSignalsTests(unittest.TestCase):
    def test_meituan_order_redirect_is_distinct_from_generically_blocked_requests(self):
        client = Mock()
        day = date(2026, 12, 3)
        for location, expected in (("/login/index.html?return=private", "OTA_AUTH_REQUIRED\\[meituan\\]"),
                                   ("/security/verify", "订单接口 HTTP 302"),
                                   ("https://other.example/login", "订单接口 HTTP 302")):
            with self.subTest(location=location):
                client.get.return_value = Mock(url=meituan_order_detail_data.API_URL,
                                               status_code=302, headers={"Location": location})
                with self.assertRaisesRegex(RuntimeError, expected) as error:
                    meituan_order_detail_data.request_page(client, day, day, 0)
                self.assertNotIn("private", str(error.exception))

    def test_meituan_business_api_distinguishes_explicit_login_from_verification(self):
        client = bussiness_data.MeituanDashboardClient("dummy")
        response = Mock(url=client.base_url, status_code=200)
        with patch.object(bussiness_data.requests, "get", return_value=response):
            response.json.return_value = {"code": 401, "message": "请重新登录"}
            with self.assertRaisesRegex(RuntimeError, r"OTA_AUTH_REQUIRED\[meituan\]"):
                client._get_api(client.base_url, {})
            response.json.return_value = {"code": 401, "message": "安全验证"}
            with self.assertRaisesRegex(RuntimeError, "安全验证") as error:
                client._get_api(client.base_url, {})
            self.assertNotIn("OTA_AUTH_REQUIRED", str(error.exception))

    def test_promotion_oauth_login_is_reported_only_for_known_frame(self):
        page = SimpleNamespace(url="https://me.meituan.com/ebooking/merchant/fullPathIframe", frames=[])
        page.frames.append(SimpleNamespace(url="https://epassport.meituan.com/oauth-verify"))
        check_promotion_login(page)
        page.frames.append(SimpleNamespace(url="https://epassport.meituan.com/oauth-login?state=private"))
        with self.assertRaisesRegex(RuntimeError, r"OTA_AUTH_REQUIRED\[meituan_promotion\]") as error:
            check_promotion_login(page)
        self.assertNotIn("private", str(error.exception))
        page.url = "https://me.meituan.com/login/index.html"
        with self.assertRaisesRegex(RuntimeError, r"OTA_AUTH_REQUIRED\[meituan\]"):
            check_promotion_login(page)

    def test_ctrip_api_distinguishes_explicit_login_redirect_from_other_non_json(self):
        client = ctrip_flow_conversion_data.FlowBrowserClient()
        client.page = Mock(url="https://ebooking.ctrip.com/home/mainland")
        result = {"url": "https://ebooking.ctrip.com/security/verify", "body": None}
        client.page.evaluate.return_value = result
        with self.assertRaisesRegex(RuntimeError, "flow request was blocked") as error:
            client.post_json("/api", {})
        self.assertNotIn("OTA_AUTH_REQUIRED", str(error.exception))

        result["url"] = "https://ebooking.ctrip.com/login/index?return=private"
        with self.assertRaisesRegex(RuntimeError, r"OTA_AUTH_REQUIRED\[ctrip\]") as error:
            client.post_json("/api", {})
        self.assertNotIn("private", str(error.exception))

    def test_meituan_video_status_303_and_ctrip_302_redirect_emit_auth_required(self):
        import ctrip_common
        import meituan_video_upload_status_data
        sys.path.insert(0, str(ROOT / "OTA采集服务"))
        import promotion_balance

        with self.assertRaisesRegex(RuntimeError, r"OTA_AUTH_REQUIRED\[meituan\]"):
            meituan_video_upload_status_data.video_rows_from_payload({"status": 303})

        redir_login = Mock(url="https://ebooking.ctrip.com/api", status_code=302,
                           headers={"Location": "/login/index.html?from=api"})
        with self.assertRaisesRegex(RuntimeError, r"OTA_AUTH_REQUIRED\[ctrip\]"):
            ctrip_common.check_login_response(redir_login, "https://ebooking.ctrip.com/api")

        redir_other = Mock(url="https://ebooking.ctrip.com/api", status_code=302,
                           headers={"Location": "/security/verify"})
        ctrip_common.check_login_response(redir_other, "https://ebooking.ctrip.com/api")

        with patch.dict("os.environ", {"CTRIP_COOKIE": "fake-cookie"}), \
             patch.object(promotion_balance.requests, "post", return_value=redir_login):
            with self.assertRaisesRegex(RuntimeError, r"OTA_AUTH_REQUIRED\[ctrip\]"):
                promotion_balance.fetch_balance("ctrip")


if __name__ == "__main__":
    unittest.main()
