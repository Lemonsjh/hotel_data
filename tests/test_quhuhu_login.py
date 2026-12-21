"""去呼呼 PMS 账号密码登录、配置页接入与 provider 集成单元测试。"""
from __future__ import annotations

import base64
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import unquote

import requests

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "OTA采集服务"
if str(SERVICE) not in sys.path:
    sys.path.insert(0, str(SERVICE))

import local_reset
import panel
import pms_history_retention
import pms_providers
import quhuhu_login
import room_mapping_store
import runner


def _fake_response(
    status_code: int = 200,
    *,
    json_data=None,
    text: str = "",
    url: str = "",
):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.url = url
    if isinstance(json_data, Exception):
        resp.json.side_effect = json_data
    elif json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("not json")
    return resp


class QuhuhuCryptoAndAuthTests(unittest.TestCase):
    def test_spki_rsa_key_and_pkcs1_v15_encryption(self):
        n, e = quhuhu_login.parse_spki_rsa_public_key()
        self.assertEqual(n.bit_length(), 1024)
        self.assertEqual(e, 65537)

        c1 = quhuhu_login.rsa_encrypt_pkcs1_v15("20261218163000demo_user")
        c2 = quhuhu_login.rsa_encrypt_pkcs1_v15("20261218163000demo_user")
        self.assertEqual(len(base64.b64decode(c1)), 128)
        self.assertEqual(len(base64.b64decode(c2)), 128)
        self.assertNotEqual(c1, c2)

        with self.assertRaises(ValueError):
            quhuhu_login.rsa_encrypt_pkcs1_v15("a" * 120)

    def test_authenticate_success_sets_cookies_and_extracts_hotel_name(self):
        for code in ("0000", "0"):
            with self.subTest(code=code):
                session = requests.Session()
                login_page = _fake_response(200, text="<html>login</html>", url=quhuhu_login.LOGIN_PAGE_URL)
                login_api = _fake_response(
                    200,
                    json_data={
                        "code": code,
                        "msg": "success",
                        "data": {"userId": "u1001", "username": "hotel_admin", "expire": "3600"},
                    },
                    url=quhuhu_login.LOGIN_API_URL,
                )
                room_page = _fake_response(
                    200,
                    text='<script>window.__INIT__={"hotelName":"去呼呼测试门店"};</script>',
                    url=quhuhu_login.ROOM_STATUS_URL,
                )
                with patch.object(session, "get", side_effect=[login_page, room_page]) as mock_get, \
                     patch.object(session, "post", return_value=login_api) as mock_post:
                    info = quhuhu_login.authenticate(
                        session,
                        " hotel_admin ",
                        "Secr3t!@#",
                        now=datetime(2026, 12, 18, 16, 35, 42),
                    )
                self.assertEqual(info, {"hotel_name": "去呼呼测试门店"})
                self.assertEqual(mock_get.call_count, 2)
                mock_post.assert_called_once()
                posted = mock_post.call_args.kwargs["data"]
                self.assertEqual(posted["rememberMe"], "true")
                self.assertEqual(posted["bizType"], "pms")
                self.assertEqual(posted["agreed"], "true")
                self.assertEqual(len(base64.b64decode(posted["username"])), 128)
                self.assertEqual(len(base64.b64decode(posted["password"])), 128)
                self.assertEqual(mock_post.call_args.kwargs["headers"]["X-Requested-With"], "XMLHttpRequest")
                self.assertEqual(session.cookies.get("userId", domain=".quhuhu.com"), "u1001")
                self.assertEqual(session.cookies.get("username", domain=".quhuhu.com"), "hotel_admin")
                self.assertEqual(session.cookies.get("expire", domain=".quhuhu.com"), "3600")

    def test_authenticate_encodes_non_ascii_cookie_values_for_latin1_headers(self):
        session = requests.Session()
        login_page = _fake_response(200, text="<html>login</html>", url=quhuhu_login.LOGIN_PAGE_URL)
        login_api = _fake_response(
            200,
            json_data={
                "code": "0000",
                "data": {"userId": "u1001", "username": "测试前台", "expire": "3600"},
            },
            url=quhuhu_login.LOGIN_API_URL,
        )
        room_page = _fake_response(200, text="<html>ok</html>", url=quhuhu_login.ROOM_STATUS_URL)
        with patch.object(session, "get", side_effect=[login_page, room_page]), \
             patch.object(session, "post", return_value=login_api):
            info = quhuhu_login.authenticate(session, "13800138000", "Secr3t!@#")
        self.assertEqual(info, {"hotel_name": ""})
        cookie_val = session.cookies.get("username", domain=".quhuhu.com")
        self.assertEqual(cookie_val, "%E6%B5%8B%E8%AF%95%E5%89%8D%E5%8F%B0")
        cookie_val.encode("latin-1")

    def test_authenticate_rejects_bad_credentials_and_captcha_without_retry(self):
        cases = [
            ("1501", "账号或密码错误", "核对账号和密码"),
            ("1503", "需要验证码", "图形验证码"),
            ("1502", "验证码错误", "验证码"),
            ("9999", "系统繁忙", "系统繁忙"),
        ]
        for code, msg, expected in cases:
            with self.subTest(code=code):
                session = requests.Session()
                login_page = _fake_response(200, text="<html></html>", url=quhuhu_login.LOGIN_PAGE_URL)
                login_api = _fake_response(200, json_data={"code": code, "msg": msg}, url=quhuhu_login.LOGIN_API_URL)
                with patch.object(session, "get", return_value=login_page), \
                     patch.object(session, "post", return_value=login_api) as mock_post:
                    with self.assertRaisesRegex(ValueError, expected):
                        quhuhu_login.authenticate(session, "user", "pass")
                mock_post.assert_called_once()

    def test_authenticate_rejects_redirect_back_to_login_index(self):
        session = requests.Session()
        login_page = _fake_response(200, text="<html></html>", url=quhuhu_login.LOGIN_PAGE_URL)
        login_api = _fake_response(200, json_data={"code": "0000", "data": {}}, url=quhuhu_login.LOGIN_API_URL)
        redirected = _fake_response(200, text="<html>login</html>", url=quhuhu_login.LOGIN_PAGE_URL)
        with patch.object(session, "get", side_effect=[login_page, redirected]), \
             patch.object(session, "post", return_value=login_api):
            with self.assertRaisesRegex(ValueError, "未能进入酒店房态页"):
                quhuhu_login.authenticate(session, "user", "pass")

    def test_authenticate_handles_network_and_http_errors(self):
        session = requests.Session()
        with patch.object(session, "get", side_effect=requests.ConnectionError("refused")):
            with self.assertRaisesRegex(ValueError, "无法连接去呼呼 PMS 登录页"):
                quhuhu_login.authenticate(session, "user", "pass")

        login_page = _fake_response(200, text="<html></html>", url=quhuhu_login.LOGIN_PAGE_URL)
        with patch.object(session, "get", return_value=login_page), \
             patch.object(session, "post", return_value=_fake_response(502)):
            with self.assertRaisesRegex(ValueError, "HTTP 502"):
                quhuhu_login.authenticate(session, "user", "pass")


class QuhuhuPanelAndIntegrationTests(unittest.TestCase):
    def test_panel_login_quhuhu_validates_saves_and_preserves_password(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            config = Path(directory) / "settings.json"
            runner.save_json(config, local_reset.default_settings())
            with patch.object(runner, "CONFIG_PATH", config), \
                 patch.object(panel.platform_login, "read_status", return_value={}):
                client = panel.app.test_client()

                # 1. Missing fields
                with patch.object(quhuhu_login, "authenticate") as auth:
                    resp = client.post("/pms/quhuhu/login", data={"quhuhu.username": "u1", "quhuhu.password": ""})
                self.assertEqual(resp.status_code, 302)
                self.assertIn("请填写去呼呼的账号和密码", unquote(resp.headers["Location"]))
                auth.assert_not_called()

                # 2. Failed auth does not save
                with patch.object(quhuhu_login, "authenticate", side_effect=ValueError("账号密码错误")):
                    resp = client.post("/pms/quhuhu/login", data={"quhuhu.username": "u1", "quhuhu.password": "bad"})
                self.assertEqual(resp.status_code, 302)
                self.assertIn("账号密码错误", unquote(resp.headers["Location"]))
                self.assertEqual(runner.load_settings()["pms"]["provider"], "byh")

                # 3. Successful auth saves credentials, switches provider, disables other PMS
                with patch.object(quhuhu_login, "authenticate", return_value={"hotel_name": "去呼呼示例酒店"}) as auth:
                    resp = client.post(
                        "/pms/quhuhu/login",
                        data={"quhuhu.username": " qhh_user ", "quhuhu.password": " Pass 123 "},
                    )
                self.assertEqual(resp.status_code, 302)
                self.assertIn("notice=", resp.headers["Location"])
                auth.assert_called_once()
                self.assertEqual(auth.call_args.args[1:], ("qhh_user", " Pass 123 "))

                loaded = runner.load_settings()
                self.assertEqual(loaded["pms"]["provider"], "quhuhu")
                self.assertTrue(loaded["quhuhu"]["enabled"])
                self.assertFalse(loaded["pms"]["enabled"])
                self.assertFalse(loaded["bdx"]["enabled"])
                self.assertEqual(loaded["quhuhu"]["username"], "qhh_user")
                self.assertEqual(loaded["quhuhu"]["password"], " Pass 123 ")
                self.assertEqual(loaded["quhuhu"]["hotel_name"], "去呼呼示例酒店")

                # 4. Rendered /config page shows quhuhu card without password mask
                html = client.get("/config").get_data(as_text=True)
                self.assertIn('data-pms-card="quhuhu"', html)
                self.assertIn("value='quhuhu' selected", html)
                self.assertIn("formaction='/pms/quhuhu/login'", html)
                self.assertIn("去呼呼示例酒店", html)
                self.assertNotIn(" Pass 123 ", html)

                # 5. Re-login with same username and blank password reuses saved password
                with patch.object(quhuhu_login, "authenticate", return_value={"hotel_name": ""}) as auth:
                    resp = client.post(
                        "/pms/quhuhu/login",
                        data={"quhuhu.username": "qhh_user", "quhuhu.password": ""},
                    )
                self.assertEqual(resp.status_code, 302)
                self.assertIn("notice=", resp.headers["Location"])
                self.assertEqual(auth.call_args.args[1:], ("qhh_user", " Pass 123 "))
                # Existing hotel_name is preserved when new login returns empty hotel_name
                self.assertEqual(runner.load_settings()["quhuhu"]["hotel_name"], "去呼呼示例酒店")

                # 6. Different username with blank password does NOT reuse old password
                with patch.object(quhuhu_login, "authenticate") as auth:
                    resp = client.post(
                        "/pms/quhuhu/login",
                        data={"quhuhu.username": "other_user", "quhuhu.password": ""},
                    )
                self.assertEqual(resp.status_code, 302)
                self.assertIn("请填写去呼呼的账号和密码", unquote(resp.headers["Location"]))
                auth.assert_not_called()

    def test_runner_env_warnings_availability_and_mappings_for_quhuhu(self):
        settings = local_reset.default_settings()
        settings.pop("quhuhu", None)
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            config = Path(directory) / "settings.json"
            runner.save_json(config, settings)
            with patch.object(runner, "CONFIG_PATH", config):
                loaded = runner.load_settings()
        self.assertEqual(loaded["pms"]["provider"], "byh")
        self.assertEqual(loaded["quhuhu"], pms_providers.QUHUHU_DEFAULTS)

        self.assertTrue(pms_providers.apply_provider_selection(loaded, "quhuhu"))
        self.assertIn("去呼呼 PMS 缺少账号或密码", " ".join(runner.config_warnings(loaded)))
        loaded["quhuhu"].update(username="qhh_user", password=" secret ", hotel_name="去呼呼测试店")
        self.assertNotIn("去呼呼 PMS 缺少账号或密码", " ".join(runner.config_warnings(loaded)))

        env = runner.build_env(loaded, "quhuhu")
        self.assertEqual(env["QUHUHU_PMS_USERNAME"], "qhh_user")
        self.assertEqual(env["QUHUHU_PMS_PASSWORD"], " secret ")
        self.assertEqual(env["QUHUHU_PMS_HOTEL_NAME"], "去呼呼测试店")

        # Room status and JY01 collectors are registered and resolve cleanly
        self.assertTrue(pms_providers.task_is_available("pms_fetch", "pms", loaded))
        expected_scripts = [
            "ota_mapping_report.py", "collector.py", "booking_report.py", "daily_report.py", "monthly_report.py",
            "room_performance_report.py", "classification_report.py", "revenue_report.py", "guest_report.py",
        ]
        self.assertEqual(
            runner.task_specs("pms_fetch", loaded),
            [("quhuhu", name, []) for name in expected_scripts],
        )
        for name in expected_scripts:
            self.assertEqual(runner.script_path(loaded, "quhuhu", name), ROOT / "quhuhu_pms" / name)
            self.assertTrue((ROOT / "quhuhu_pms" / name).is_file())

        # Room mapping & history retention namespaces
        self.assertEqual(room_mapping_store.active_pms_platform(loaded), "pms_quhuhu")
        self.assertEqual(room_mapping_store.forecast_source_label(loaded), "PMS（去呼呼）")
        self.assertEqual(room_mapping_store.defaults(loaded)["pms_hotel_name"], "去呼呼测试店")
        self.assertIn("PMS（去呼呼）", pms_history_retention.SOURCES)


if __name__ == "__main__":
    unittest.main()
