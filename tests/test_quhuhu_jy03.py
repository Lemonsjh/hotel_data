"""去呼呼 JY03 经营月报窗口计算、指标解析与夜审门禁单元测试。"""
from __future__ import annotations

import sys
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "OTA采集服务"
for p in (str(ROOT), str(SERVICE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import collection_schema
from quhuhu_pms import common, monthly_report


def _daily_payload(*, rooms_all=703, maint=21, rn="247.0", rev="55319.71", occ="35.14%", adr="223.97", revpar="78.69"):
    return {
        "itemList": [
            {"itemCode": "rooms_all", "dataOfCurMonth": rooms_all},
            {"itemCode": "rooms_in_maintenance", "dataOfCurMonth": maint},
            {"itemCode": "roomnights", "dataOfCurMonth": rn},
            {"itemCode": "total_roomrate", "dataOfCurMonth": rev},
            {"itemCode": "occupancy_rate", "dataOfCurMonth": occ},
            {"itemCode": "avg_roomprice", "dataOfCurMonth": adr},
            {"itemCode": "revpar", "dataOfCurMonth": revpar},
        ]
    }


class QuhuhuJy03Tests(unittest.TestCase):
    def test_collection_months_initial_daily_new_year_and_feb(self):
        # 首次（12月20日）：本年1-12月 + 最近3个月去年同期（10/11/12）
        initial = monthly_report.collection_months(date(2026, 12, 20), False)
        self.assertEqual(len(initial), 15)
        self.assertEqual(initial[:3], [date(2025, 10, 31), date(2025, 11, 30), date(2025, 12, 19)])
        self.assertEqual(initial[3], date(2026, 1, 31))
        self.assertEqual(initial[-1], date(2026, 12, 19))

        # 日常：昨日所属月及去年同期
        daily = monthly_report.collection_months(date(2026, 12, 20), True)
        self.assertEqual(daily, [date(2025, 12, 19), date(2026, 12, 19)])

        # 元旦首次：只处理上年12月及前一年12月
        new_year = monthly_report.collection_months(date(2027, 1, 1), False)
        self.assertEqual(new_year, [date(2025, 12, 31), date(2026, 12, 31)])

        # 二月初首次：仅本年1-2月及其去年同期，不拉前年12月
        feb = monthly_report.collection_months(date(2026, 2, 5), False)
        self.assertEqual(feb, [date(2025, 1, 31), date(2025, 2, 4), date(2026, 1, 31), date(2026, 2, 4)])

        # 闰年二月末（3月1日）：自动对齐去年2月28日
        leap = monthly_report.collection_months(date(2028, 3, 1), True)
        self.assertEqual(leap, [date(2027, 2, 28), date(2028, 2, 29)])

    def test_parse_month_metrics_and_empty_month(self):
        m = monthly_report.parse_month_metrics(_daily_payload(), date(2026, 12, 19))
        self.assertEqual(m["room_count"], 703)
        self.assertEqual(m["maintain_rooms"], 21)
        self.assertEqual(m["room_nights"], Decimal("247.00"))
        self.assertEqual(m["room_revenue"], Decimal("55319.71"))
        self.assertEqual(m["occupancy_rate"], Decimal("35.14"))
        self.assertEqual(m["adr"], Decimal("223.97"))
        self.assertEqual(m["revpar"], Decimal("78.69"))

        empty = monthly_report.parse_month_metrics(
            _daily_payload(rooms_all=0, maint=0, rn="0", rev="0", occ="0%", adr="0", revpar="0"),
            date(2025, 1, 31),
        )
        self.assertIsNone(empty)

    def test_collect_skips_unfinished_night_audit_and_empty_prior_month(self):
        snap = datetime(2026, 12, 20, 16, 0, 0)
        with patch.object(common, "authenticate", return_value={"hotel_name": "隐序黔灵酒店"}), \
             patch.object(common, "request_json", return_value={"nightAuditInfo": {"hotelDate": "2026-12-19"}}):
            self.assertIsNone(
                monthly_report.collect("yxql", "u", "p", "隐序黔灵酒店", initialized=True, snapshot=snap, clock=lambda: snap)
            )

        # 去年同期无数据跳过，当月正常返回
        responses = [
            {"nightAuditInfo": {"hotelDate": "2026-12-20"}},
            _daily_payload(rooms_all=0, maint=0, rn="0", rev="0", occ="0%", adr="0", revpar="0"),
            _daily_payload(),
        ]
        with patch.object(common, "authenticate", return_value={"hotel_name": "隐序黔灵酒店"}), \
             patch.object(common, "request_json", side_effect=responses):
            rows = monthly_report.collect("yxql", "u", "p", "隐序黔灵酒店", initialized=True, snapshot=snap, clock=lambda: snap)
        self.assertEqual([r["period_month"] for r in rows], ["2026-12"])

    def test_collection_schema_maps_monthly_report_to_jy03(self):
        tables = collection_schema.required_tables(
            "pms_fetch", [("quhuhu", ROOT / "quhuhu_pms" / "monthly_report.py", [])]
        )
        self.assertEqual(tables, {"hotel_room_type_mapping", "jy03_hotel_statistics_month"})


if __name__ == "__main__":
    unittest.main()
