import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "OTA采集服务"))
import bdx_login
import panel


class BdxLoginTests(unittest.TestCase):
    def test_login_posts_the_web_form_without_following_redirects(self):
        session = Mock()
        session.post.return_value.status_code = 200
        session.post.return_value.json.return_value = {"Status": True, "Data": {"HotelName": "  北斗星测试酒店  "}}
        self.assertEqual(bdx_login.authenticate(session, "0019", "operator", "password"), "北斗星测试酒店")
        args, kwargs = session.post.call_args
        self.assertEqual(args, (bdx_login.BASE_URL + "/login/login",))
        self.assertEqual(kwargs["data"], {
            "PmsId": "0019", "Account": "operator", "password": "password", "uid": "", "Identification": "",
        })
        self.assertFalse(kwargs["allow_redirects"])

    def test_login_accepts_a_successful_response_without_hotel_name(self):
        session = Mock()
        session.post.return_value.status_code = 200
        for data in (None, {}, {"HotelName": "  "}, {"HotelName": {"name": "北斗星测试酒店"}}):
            with self.subTest(data=data):
                session.post.return_value.json.return_value = {"Status": True, "Data": data}
                self.assertEqual(bdx_login.authenticate(session, "0019", "operator", "password"), "")

    def test_bdx_config_login_saves_only_after_platform_accepts_credentials(self):
        settings = {"pms": {"provider": "pms"}, "bdx": {"hotel_code": "0019", "username": "operator",
                                                       "password": "saved-password", "hotel_name": "旧名称"}}
        client = panel.app.test_client()
        form = {"bdx.hotel_code": "0019", "bdx.username": "operator", "bdx.password": ""}
        with (patch.object(panel.runner, "load_settings", return_value=settings),
              patch.object(panel.runner, "save_json") as save,
              patch.object(panel.runner.config_transaction, "transaction", return_value=nullcontext()),
              patch.object(bdx_login, "authenticate") as authenticate):
            result = client.post("/pms/bdx/login", data={**form, "bdx.username": "different"})
            self.assertIn("error", parse_qs(urlparse(result.location).query))
            authenticate.assert_not_called()
            save.assert_not_called()

            authenticate.side_effect = ValueError("平台拒绝登录")
            result = client.post("/pms/bdx/login", data=form)
            self.assertIn("error", parse_qs(urlparse(result.location).query))
            save.assert_not_called()

            authenticate.side_effect = None
            authenticate.return_value = "北斗星测试酒店"
            result = client.post("/pms/bdx/login", data=form)
            self.assertIn("notice", parse_qs(urlparse(result.location).query))
            self.assertEqual(authenticate.call_args.args[1:], ("0019", "operator", "saved-password"))
            self.assertEqual(settings["pms"]["provider"], "bdx")
            self.assertEqual(settings["bdx"]["hotel_name"], "北斗星测试酒店")
            save.assert_called_once_with(panel.runner.CONFIG_PATH, settings)
            card = next(section for section in panel.CONFIG_SECTIONS if section["key"] == "bdx")
            with panel.app.test_request_context("/config"):
                rendered = panel.config_section(settings, card)
            self.assertIn("酒店名称", rendered)
            self.assertIn("北斗星测试酒店", rendered)
            self.assertNotIn("name='bdx.hotel_name'", rendered)

    def test_missing_hotel_name_keeps_saved_name_and_warns(self):
        for hotel_code in ("0019", "0020"):
            with self.subTest(hotel_code=hotel_code):
                settings = {"pms": {"provider": "bdx"}, "bdx": {"hotel_code": "0019", "hotel_name": "旧名称"}}
                form = {"bdx.hotel_code": hotel_code, "bdx.username": "operator", "bdx.password": "password"}
                with (patch.object(panel.runner, "load_settings", return_value=settings),
                      patch.object(panel.runner, "save_json") as save,
                      patch.object(panel.runner.config_transaction, "transaction", return_value=nullcontext()),
                      patch.object(bdx_login, "authenticate", return_value="")):
                    result = panel.app.test_client().post("/pms/bdx/login", data=form)
                messages = parse_qs(urlparse(result.location).query)
                self.assertTrue(any("未识别到酒店名称" in message for values in messages.values() for message in values))
                self.assertEqual(settings["bdx"]["hotel_code"], hotel_code)
                self.assertEqual(settings["bdx"]["hotel_name"], "旧名称")
                save.assert_called_once_with(panel.runner.CONFIG_PATH, settings)
