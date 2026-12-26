"""促销状态接口、身份与页面降级保护；全部使用假响应。"""
import sys
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "美团OTA数据采集代码"))
import meituan_promotion_status_checks as checks


def frame(host, body="", states=(), tags=(), button=False):
    result = MagicMock(url=f"https://{host}/test")

    def locator(selector):
        loc = MagicMock()
        loc.count.return_value = int(button) if selector == ".pc-cpn-sign-button" else 0
        loc.first.is_visible.return_value = button
        loc.inner_text.return_value = body
        loc.all_text_contents.return_value = tags if "top-tag" in selector else states
        return loc

    result.locator.side_effect = locator
    return result


class PromotionStatusAPITests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.page = MagicMock(url=checks.WORKBENCH_URL)
        self.page.frames = []
        clock = self.stack.enter_context(patch.object(checks, "time"))
        clock.monotonic.side_effect = lambda: self.page.wait_for_timeout.call_count * 0.5
        self.callbacks = {}
        self.page.on.side_effect = lambda event, callback: self.callbacks.update({event: callback})
        for name, value in {"POI_ID": "123", "PARTNER_ID": "456", "PAGE_CHECK_SECONDS": 1}.items():
            self.stack.enter_context(patch.object(checks, name, value))
        self.open_page = self.stack.enter_context(patch.object(checks, "status_page", return_value=nullcontext(self.page)))
        self.stack.enter_context(patch.object(checks, "require_backend_session"))
        self.stack.enter_context(patch.object(checks, "wait_for_workbench_wrapper"))
        self.click = self.stack.enter_context(patch.object(checks, "click_workbench_menu"))

    def capture(self, url, payload, http=200):
        response = SimpleNamespace(url=url, status=http, json=lambda: payload)

        def open_page(_url, *, on_response=None):
            if on_response:
                on_response(response)
            return nullcontext(self.page)

        self.open_page.side_effect = open_page
        self.click.side_effect = lambda *args: self.callbacks["response"](response)

    @staticmethod
    def invoice_payload(**updates):
        return {"status": 0, "data": {"poiIdStr": "123", "partnerId": 456, "bizType": 1, **updates}}

    def test_invoice_validates_business_state_and_hotel(self):
        self.assertEqual(checks.invoice_status(self.invoice_payload()), "OPEN")
        self.assertEqual(checks.invoice_status(self.invoice_payload(bizType=2)), "CLOSED")
        self.assertEqual(checks.invoice_status(self.invoice_payload(bizType=0)), "CLOSED")
        for updates in ({"bizType": None}, {"bizType": True}, {"bizType": "1"},
                        {"poiIdStr": "other"}, {"partnerId": 999}):
            with self.subTest(updates=updates), self.assertRaises(RuntimeError):
                checks.invoice_status(self.invoice_payload(**updates))
        for payload in (None, {}, {"status": 1, "data": self.invoice_payload()["data"]},
                        {"status": 0, "data": {"poiId": 123, "partnerId": 456, "qualification": 1}}):
            with self.subTest(payload=payload), self.assertRaises(RuntimeError):
                checks.invoice_status(payload)

    def test_invoice_uses_one_readonly_request_in_existing_eb_frame(self):
        eb = frame("eb.meituan.com")
        eb.evaluate.return_value = {"http": 200, "payload": self.invoice_payload()}
        self.page.frames = [eb]
        with patch.object(checks, "find_visible_text", return_value=True):
            self.assertEqual(checks.fetch_scheduled_invoice_status(), "OPEN")
        script, ids = eb.evaluate.call_args.args
        self.assertIn("/api/v1/ebooking/invoice/find", script)
        self.assertIn("method: 'GET'", script)
        self.assertIn("credentials: 'include'", script)
        self.assertIn("AbortSignal.timeout(20000)", script)
        self.assertEqual(ids, {"poiId": "123", "partnerId": "456"})
        eb.evaluate.assert_called_once()
        self.page.goto.assert_not_called()

    def test_invoice_explicit_closed_page_needs_neither_legacy_title_nor_request(self):
        eb = frame("eb.meituan.com", body="当前门店暂未开通，\n快去开通预约发票吧！")
        self.page.frames = [eb]
        with patch.object(checks, "find_visible_text", return_value=None):
            self.assertEqual(checks.fetch_scheduled_invoice_status(), "CLOSED")
        eb.evaluate.assert_not_called()

    def test_invoice_unknown_text_and_other_origins_are_not_closed(self):
        for host, text in (("other.example", checks.INVOICE_CLOSED_TEXT),
                           ("eb.meituan.com", "预约发票功能介绍，未开通的门店可申请"),
                           ("eb.meituan.com", "正在加载")):
            item = frame(host, body=text)
            self.page.frames = [item]
            with self.subTest(host=host, text=text), patch.object(checks, "find_visible_text", return_value=None):
                with self.assertRaises(RuntimeError):
                    checks.fetch_scheduled_invoice_status()
            item.evaluate.assert_not_called()

    def test_unrecognized_diagnostics_distinguish_access_issue_and_hide_url_parameters(self):
        self.page.url = "https://me.meituan.com/ebooking/merchant/ebIframe?cookie=PRIVATE#token=PRIVATE"
        self.page.frames = [frame("tdc.meituan.com", body="安全验证")]
        with self.assertRaisesRegex(RuntimeError, "页面不可用：安全验证"):
            checks.raise_unrecognized_status(self.page, checks.HIGHLIGHTS_NAME)
        self.page.frames = [frame("tdc.meituan.com", body="正在加载")]
        with self.assertRaises(RuntimeError) as error:
            checks.raise_unrecognized_status(self.page, checks.HIGHLIGHTS_NAME)
        self.assertIn("tdc.meituan.com", str(error.exception))
        self.assertNotIn("PRIVATE", str(error.exception))
        self.assertNotIn("cookie=", str(error.exception))

    def test_invoice_failures_never_fall_back_to_open_or_retry(self):
        eb = frame("eb.meituan.com", body="酒店发票信息维护")
        self.page.frames = [eb]
        for response in ({"http": 403, "payload": None}, {"http": 200, "payload": {"status": 1}},
                         {"http": 200, "payload": self.invoice_payload(poiIdStr="other")}):
            eb.evaluate.reset_mock()
            eb.evaluate.return_value = response
            with self.subTest(response=response), patch.object(checks, "find_visible_text", return_value=True):
                with self.assertRaises(RuntimeError):
                    checks.fetch_scheduled_invoice_status()
            eb.evaluate.assert_called_once()

    def test_invoice_does_not_run_in_wrong_origin_or_without_business_page(self):
        other = frame("other.example")
        self.page.frames = [other]
        with patch.object(checks, "find_visible_text", return_value=True), self.assertRaises(RuntimeError):
            checks.fetch_scheduled_invoice_status()
        other.evaluate.assert_not_called()
        eb = frame("eb.meituan.com")
        self.page.frames = [eb]
        with patch.object(checks, "find_visible_text", return_value=None), self.assertRaises(RuntimeError):
            checks.fetch_scheduled_invoice_status()
        eb.evaluate.assert_not_called()

    def test_welfare_waits_for_slow_redirect_without_menu_clicks(self):
        self.page.frames = [frame("me.meituan.com")]

        def redirect(_ms):
            if self.page.wait_for_timeout.call_count == 44:
                self.page.frames = [frame("gongyi.meituan.com", body="权益生效中")]

        self.page.wait_for_timeout.side_effect = redirect
        self.assertEqual(checks.fetch_public_welfare_status(), "OPEN")
        self.open_page.assert_called_once()
        self.click.assert_not_called()
        self.assertEqual(self.page.wait_for_timeout.call_count, 44)

    def test_welfare_unloaded_frame_times_out_without_saving_closed(self):
        self.page.frames = [frame("me.meituan.com")]
        with self.assertRaisesRegex(RuntimeError, "公益流量未返回明确的开通状态.*工作台未进入公益页面"):
            checks.fetch_public_welfare_status()
        self.assertEqual(self.page.wait_for_timeout.call_count, 80)
        self.open_page.assert_called_once()
        self.click.assert_not_called()

    def test_welfare_diagnostics_distinguish_navigation_loading_and_unknown_status(self):
        self.page.url = "https://me.meituan.com/ebooking/merchant/fullPathIframe?private=hidden"
        self.page.frames = [frame("me.meituan.com")]
        with self.assertRaisesRegex(RuntimeError, "公益内页未加载") as caught:
            checks.fetch_public_welfare_status()
        self.assertNotIn("hidden", str(caught.exception))
        self.page.frames.append(frame("gongyi.meituan.com"))
        with self.assertRaisesRegex(RuntimeError, "未收到商户接口的有效响应"):
            checks.fetch_public_welfare_status()
        self.capture("https://gongyi.meituan.com/api/SuggestSignFacade_queryMerchantInfo", {"status": 0})
        with self.assertRaisesRegex(RuntimeError, "页面未确认权益状态"):
            checks.fetch_public_welfare_status()

    def test_welfare_opens_hotel_entry_with_response_listener(self):
        self.page.frames = [frame("gongyi.meituan.com", body="权益生效中")]
        self.assertEqual(checks.fetch_public_welfare_status(), "OPEN")
        outer = urlparse(self.open_page.call_args.args[0])
        self.assertEqual(outer.netloc, "me.meituan.com")
        self.assertEqual(outer.path, "/ebooking/merchant/fullPathIframe")
        target = urlparse(parse_qs(outer.query)["iUrl"][0])
        self.assertEqual(target.netloc, "gongyi.meituan.com")
        self.assertTrue(target.path.endswith("/PageTransferFacade_suggestSignTransfer"))
        self.assertEqual(parse_qs(target.query)["gyType"], ["hotel"])
        self.assertTrue(callable(self.open_page.call_args.kwargs["on_response"]))
        self.click.assert_not_called()
        self.page.wait_for_timeout.assert_not_called()

    def test_welfare_does_not_classify_arbitrary_content_as_closed(self):
        for text in ("公益流量服务说明", "请登录后查看公益流量", "正在加载", "其他酒店已加入计划"):
            self.assertIsNone(checks.public_welfare_page_status([], text))
        self.assertEqual(checks.public_welfare_page_status([" 生效中 "], ""), "OPEN")
        self.assertEqual(checks.public_welfare_page_status([], "权益生效中"), "OPEN")
        self.assertEqual(checks.public_welfare_page_status(["已过期", "未生效"], ""), "CLOSED")
        self.assertIsNone(checks.public_welfare_page_status(["未知状态"], ""))

    def test_welfare_requires_explicit_successful_unsigned_modes(self):
        payload = {"status": 0, "signStatus": {"donationMode": {"ORDER": "INVALID", "CASH": "NOT_EXIST"}}}
        self.assertEqual(checks.public_welfare_merchant_status(payload), "CLOSED")
        for invalid in (None, {}, {"status": 1}, {"status": 0},
                        {"status": 0, "signStatus": {"donationMode": {"ORDER": "INVALID"}}},
                        {"status": 0, "signStatus": {"donationMode": {"ORDER": "VALID", "CASH": "INVALID"}}}):
            self.assertIsNone(checks.public_welfare_merchant_status(invalid))

    def test_welfare_unsigned_api_and_visible_enrollment_component_are_both_required(self):
        payload = {"status": 0, "signStatus": {"donationMode": {"ORDER": "INVALID", "CASH": "NOT_EXIST"}}}
        for host, http, button in (("gongyi.meituan.com", 200, True), ("other.example", 200, True),
                                   ("gongyi.meituan.com", 500, True), ("gongyi.meituan.com", 200, False)):
            self.page.frames = [frame("gongyi.meituan.com", button=button)]
            self.capture(f"https://{host}/api/SuggestSignFacade_queryMerchantInfo", payload, http)
            with self.subTest(host=host, http=http, button=button):
                if host == "gongyi.meituan.com" and http == 200 and button:
                    self.assertEqual(checks.fetch_public_welfare_status(), "CLOSED")
                else:
                    with self.assertRaises(RuntimeError):
                        checks.fetch_public_welfare_status()

    def test_highlights_api_requires_matching_hotel_and_success(self):
        for poi, http in (("123", 200), ("other", 200), ("123", 403)):
            self.capture(f"https://tdc.meituan.com/gw/api/publish/eb/highlight/query?poiId={poi}",
                         {"code": 0, "data": None}, http)
            with self.subTest(poi=poi, http=http):
                if poi == "123" and http == 200:
                    self.assertEqual(checks.fetch_hotel_highlights_status(), "CLOSED")
                else:
                    with self.assertRaises(RuntimeError):
                        checks.fetch_hotel_highlights_status()

    def test_highlights_errors_are_not_treated_as_empty(self):
        for invalid in (None, {}, {"code": 401, "data": None}, {"code": 0}):
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                checks.highlight_query_status(invalid)
        self.assertIsNone(checks.highlight_query_status({"code": 0, "data": {"total": 1}}))

    def test_highlights_uses_query_null_and_ignores_merchant_judgment(self):
        self.page.frames = []
        self.capture("https://tdc.meituan.com/gw/api/publish/eb/highlight/judge/merchant?poiId=123",
                     {"code": 0, "data": False})
        with self.assertRaises(RuntimeError):
            checks.fetch_hotel_highlights_status()
        self.capture("https://tdc.meituan.com/gw/api/publish/eb/highlight/query?poiId=123",
                     {"code": 0, "message": "success", "data": None})
        self.assertEqual(checks.fetch_hotel_highlights_status(), "CLOSED")
        self.assertIsNone(checks.highlight_query_status({"code": 0, "data": False}))

    def test_business_travel_joined_marker_supports_eb_and_me_without_dynamic_attributes(self):
        for host in ("eb.meituan.com", "me.meituan.com"):
            self.page.frames = [frame(host, body="商旅专享\n已加入商旅合作\n设置商旅专享价")]
            with self.subTest(host=host):
                self.assertEqual(checks.fetch_business_travel_status(), "OPEN")
        for host, text in (("other.example", "已加入商旅合作"),
                           ("eb.meituan.com", "商旅专享价参与福利"),
                           ("me.meituan.com", "正在加载")):
            self.page.frames = [frame(host, body=text)]
            with self.subTest(host=host, text=text), self.assertRaises(RuntimeError):
                checks.fetch_business_travel_status()

    def test_highlights_page_requires_real_cards_not_url_parameters(self):
        self.page.url += "?hasVpoiSelect=true"
        self.page.frames = [frame("other.example", tags=["在线"])]
        with self.assertRaises(RuntimeError):
            checks.fetch_hotel_highlights_status()
        for tags, expected in ((["在线"], "OPEN"), (["待提交", "驳回"], "CLOSED")):
            self.page.frames = [frame("tdc.meituan.com", tags=tags)]
            self.assertEqual(checks.fetch_hotel_highlights_status(), expected)

    def test_login_page_is_unknown_not_closed(self):
        self.page.frames = [frame("epassport.meituan.com")]
        with self.assertRaisesRegex(RuntimeError, "内页未登录"):
            checks.fetch_public_welfare_status()


if __name__ == "__main__":
    unittest.main()
