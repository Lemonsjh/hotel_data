import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "OTA采集服务"), str(ROOT)]

import local_reset
import panel
import runner
from rezen_pms.connection import read_status, run_check
from rezen_pms.client import ACCOUNTS_PATH, HOTEL_INFO_PATH, fetch_hotel_identity


class ConnectionTests(unittest.TestCase):
    def test_lookup_uses_the_current_hotel_code(self):
        account = {"body": {"rsvAccountInfoList": {"records": [{"htlCd": "A1"}]}}}
        hotel = {"body": {"A1": {"hotelCode": "A1", "hotelName": " Rezen 酒店 "}}}
        with patch("rezen_pms.client.post_json", side_effect=[account, hotel]) as request:
            self.assertEqual(fetch_hotel_identity("https://one.rezen.tech", "session", cookie="cookie"),
                             ("A1", "Rezen 酒店"))
        self.assertEqual(request.call_args_list[0].args[2], ACCOUNTS_PATH)
        self.assertEqual(request.call_args_list[0].args[3]["pageSize"], 1)
        self.assertEqual(request.call_args_list[1].args[2:], (HOTEL_INFO_PATH, {"hotelUnitCds": ["A1"]}))
        hotel["body"]["A1"]["hotelCode"] = "B1"
        with patch("rezen_pms.client.post_json", side_effect=[account, hotel]):
            self.assertEqual(fetch_hotel_identity("https://one.rezen.tech", "session"), ("A1", ""))

    def test_name_lookup_failure_keeps_successful_room_check(self):
        rows = [{"total_rooms": 5, "available_rooms": 2, "occupied_rooms": 3, "overbooking_rooms": 0}]
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, \
             patch("rezen_pms.collector._session", return_value=("session", "cookie")), \
             patch("rezen_pms.collector.collect_room_status", return_value=rows), \
             patch("rezen_pms.client.fetch_hotel_identity", side_effect=RuntimeError("暂不可用")):
            result = run_check({"rezen": {"hotel_name": ""}}, path=Path(folder) / "status.json")
        self.assertEqual(result["status"], "success")
        self.assertNotIn("hotel_name", result)

    def test_check_records_counts_without_the_session(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "status.json"

            def collect(session_token, hotel_name, **_kwargs):
                self.assertEqual(session_token, "secret-session-value")
                self.assertEqual(hotel_name, "测试酒店")
                return [{
                    "total_rooms": 5, "available_rooms": 1, "occupied_rooms": 3,
                    "overbooking_rooms": 0,
                }]

            result = run_check(
                {"rezen": {"session_token": "secret-session-value", "hotel_name": "测试酒店"}},
                collect=collect, path=path)
            stored = path.read_text(encoding="utf-8")
            self.assertNotIn("secret-session-value", stored)
            self.assertEqual(result["status"], "success")
            self.assertEqual(result["message"], "已连接，1 个房型，可售 1，已售 3")
            self.assertEqual(read_status(path)["room_types"], 1)

    def test_failed_check_keeps_the_error_without_a_session(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "status.json"

            def collect(*_args, **_kwargs):
                raise RuntimeError("请先打开并登录 Rezen One")

            result = run_check({"rezen": {"session_token": "secret-session-value"}}, collect=collect, path=path)
            self.assertEqual(result["status"], "failed")
            self.assertNotIn("secret-session-value", path.read_text(encoding="utf-8"))
            self.assertIn("打开并登录", read_status(path)["message"])

    def test_config_page_shows_the_connection_result(self):
        settings = local_reset.default_settings()
        settings["pms"]["provider"] = "meituan_rezen"
        settings["rezen"]["session_token"] = ""
        client = panel.app.test_client()
        with patch.object(runner, "load_settings", return_value=settings), \
                patch("rezen_pms.connection.read_status", return_value={"status": "never", "message": "尚未检查"}):
            page = client.get("/config").get_data(as_text=True)
        self.assertEqual(page.count("formaction='/rezen-connection'>检查连接"), 1)
        self.assertIn("尚未检查", page)
        self.assertIn("留空，从已打开的 Rezen One 读取", page)
        self.assertIn("data-rezen-connection='1'", page)

    def test_dual_config_shows_the_verified_platform_name_in_a_readonly_field(self):
        settings = local_reset.default_settings()
        settings["pms"]["provider"] = "meituan_rezen"
        settings["rezen"]["hotel_code"] = "A1"
        status = {"status": "success", "message": "已连接", "hotel_code": "A1", "hotel_name": "Rezen 独立名称"}
        client = panel.app.test_client()
        with patch.object(runner, "load_settings", return_value=settings), \
                patch("rezen_pms.connection.read_status", return_value=status):
            page = client.get("/config").get_data(as_text=True)
            self.assertIn("<input id='rezen-verified-hotel' value='Rezen 独立名称'", page)
            status["hotel_code"] = "B2"
            stale_page = client.get("/config").get_data(as_text=True)
            self.assertIn("<input id='rezen-verified-hotel' value=''", stale_page)
        self.assertIn("placeholder='检查连接后显示' readonly", page)

    def test_check_action_uses_the_form_and_does_not_echo_the_session(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "settings.json"
            runner.save_json(config, local_reset.default_settings())
            seen = {}

            def fake_check(settings, **_kwargs):
                seen["token"] = settings["rezen"]["session_token"]
                return {"status": "success", "message": "已连接，5 个房型，可售 30，已售 34"}

            client = panel.app.test_client()
            with patch.object(runner, "CONFIG_PATH", config), \
                    patch("rezen_pms.connection.run_check", side_effect=fake_check):
                response = client.post("/rezen-connection", data={
                    "pms_provider": "meituan_rezen",
                    "rezen.session_token": "secret-session-value",
                    "rezen.hotel_name": "测试酒店",
                })
            self.assertEqual(seen["token"], "secret-session-value")
            location = response.headers["Location"]
            self.assertNotIn("secret-session-value", location)
            self.assertIn("5", location)
            saved = json.loads(config.read_text(encoding="utf-8"))
            self.assertEqual(saved["rezen"]["hotel_name"], "测试酒店")
            self.assertEqual(saved["pms"]["provider"], "meituan_rezen")

    def _post_rezen_check(self, result, *, settings=None, notice=None, **fields):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            config = Path(folder) / "settings.json"
            runner.save_json(config, settings or local_reset.default_settings())
            with patch.object(runner, "CONFIG_PATH", config), \
                    patch("rezen_pms.connection.run_check", return_value=result):
                response = panel.app.test_client().post("/rezen-connection", data=fields)
            saved = json.loads(config.read_text(encoding="utf-8"))
        self.assertEqual(response.status_code, 302)
        if notice is not None:
            params = parse_qs(urlsplit(response.headers["Location"]).query)
            self.assertIn(notice, params["notice"][0])
        return saved

    def test_connection_fills_empty_rezen_name_after_success(self):
        saved = self._post_rezen_check(
            {"status": "success", "message": "已连接", "hotel_code": "A1", "hotel_name": "已识别酒店"},
            pms_provider="rezen", **{"rezen.hotel_name": ""},
        )
        self.assertEqual(saved["rezen"]["hotel_name"], "已识别酒店")
        self.assertEqual(saved["rezen"]["hotel_code"], "A1")

    def test_connection_keeps_manual_name_or_leaves_unverified_name_blank(self):
        cases = [("success", "表单酒店名", "A1"), ("failed", "", "")]
        for status, manual_name, expected_code in cases:
            with self.subTest(status=status):
                saved = self._post_rezen_check(
                    {"status": status, "message": "检查结果", "hotel_code": "A1", "hotel_name": "已识别酒店"},
                    pms_provider="rezen", **{"rezen.hotel_name": manual_name},
                )
                self.assertEqual(saved["rezen"]["hotel_name"], manual_name)
                self.assertEqual(saved["rezen"].get("hotel_code", ""), expected_code)

    def test_dual_connection_shows_rezen_name_without_saving_it(self):
        for old_name in ("", "旧 Rezen 名称"):
            with self.subTest(old_name=old_name):
                saved = self._post_rezen_check(
                    {"status": "success", "message": "已连接", "hotel_code": "A1", "hotel_name": "Rezen 酒店"},
                    notice="Rezen 酒店", pms_provider="meituan_rezen",
                    **{"rezen.hotel_name": old_name, "meituan_pms.hotel_name": "美团酒店"},
                )
                self.assertEqual(saved["rezen"]["hotel_name"], old_name)
                self.assertEqual(saved["rezen"]["hotel_code"], "A1")
                self.assertEqual(saved["meituan_pms"]["hotel_name"], "美团酒店")
                self.assertNotIn("hotel_name", saved["meituan_rezen"])

    def test_bound_rezen_code_rejects_a_different_logged_in_hotel(self):
        rows = [{"total_rooms": 5, "available_rooms": 2, "occupied_rooms": 3, "overbooking_rooms": 0}]
        settings = local_reset.default_settings()
        settings["rezen"].update(hotel_code="A1", hotel_name="原酒店")
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, \
             patch("rezen_pms.collector._session", return_value=("session", "cookie")), \
             patch("rezen_pms.collector.collect_room_status", return_value=rows), \
             patch("rezen_pms.client.fetch_hotel_identity", return_value=("B1", "另一家酒店")):
            result = run_check(settings, path=Path(folder) / "status.json")
        self.assertEqual(result["status"], "failed")
        saved = self._post_rezen_check(result, settings=settings, pms_provider="rezen")
        self.assertEqual(saved["rezen"]["hotel_code"], "A1")
        self.assertEqual(saved["rezen"]["hotel_name"], "原酒店")
