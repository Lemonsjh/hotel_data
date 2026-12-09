"""双 PMS 用平台酒店标识核对登录，显示名可独立变化。"""
import os
from datetime import datetime
import unittest
from unittest.mock import MagicMock, patch

from pms_dual.business import SOURCE, hotel_context, month_row
from pms_dual.store import write_jy03
from rezen_pms import collector


class DualHotelIdentityTests(unittest.TestCase):
    def test_meituan_org_id_is_checked_and_its_name_labels_the_combined_rows(self):
        settings = {"HOTEL_ID": "h1", "MEITUAN_PMS_ORG_ID": "5678", "MEITUAN_PMS_COOKIE": "cookie",
                    "MEITUAN_PMS_HOTEL_NAME": "美团显示名", "REZEN_HOTEL_NAME": "Rezen 显示名",
                    "REZEN_HOTEL_CODE": "A1"}
        with patch.dict(os.environ, settings), patch("meituan_pms.manual_login.read_hotel_identity") as read:
            read.return_value = {"org_id": "5678", "hotel_name": "美团官方全名"}
            self.assertEqual(hotel_context(), ("h1", "美团官方全名"))
            read.assert_called_once_with("cookie")
            read.return_value["hotel_name"] = ""
            self.assertEqual(hotel_context(), ("h1", "美团显示名"))
            read.return_value["org_id"] = "9999"
            with self.assertRaisesRegex(ValueError, "机构 ID 与配置不符"):
                hotel_context()

    def test_rezen_checks_the_current_session_when_the_client_switches(self):
        collector._verify_hotel_code.cache_clear()
        self.addCleanup(collector._verify_hotel_code.cache_clear)
        with patch.dict(os.environ, {"REZEN_HOTEL_CODE": "A1"}), \
             patch.object(collector, "_session", side_effect=[("first", "cookie1"), ("first", "cookie1"),
                                                              ("switched", "cookie2")]), \
             patch.object(collector, "fetch_hotel_code", side_effect=["A1", "B2"]) as fetch:
            base = "https://one.rezen.tech"
            self.assertEqual(collector.verified_session(base, "", ""), ("first", "cookie1"))
            self.assertEqual(collector.verified_session(base, "", ""), ("first", "cookie1"))
            with self.assertRaisesRegex(ValueError, "酒店编号与配置不符"):
                collector.verified_session(base, "", "")
        self.assertEqual(fetch.call_count, 2)

    def test_month_refresh_replaces_old_meituan_name_only_for_written_months(self):
        stats = {"room_count": 100, "maintain_rooms": 0, "nights": 80, "revenue": "1000"}
        snapshot = datetime(2026, 12, 9, 18)
        rows = [month_row(month, stats, "h1", "美团新名称", snapshot) for month in ("2026-10", "2026-12")]
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [("h1",)]
        with patch("pms_dual.store.ensure_table"), patch("pms_dual.store._cleanup"):
            write_jy03(rows, connection=connection)
        sql, values = cursor.execute.call_args.args
        self.assertIn("hotel_name<>%s", sql)
        self.assertIn("`period_month` IN (%s, %s)", sql)
        self.assertEqual(values, ("h1", SOURCE, "美团新名称", "总营业指标", "总营业指标", "2026-10", "2026-12"))
        connection.commit.assert_called_once()
