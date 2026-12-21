"""去呼呼 JD02 离店客单与同住人明细单元测试。"""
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
from quhuhu_pms import common, guest_report


class QuhuhuJd02Tests(unittest.TestCase):
    def test_build_guest_rows_keeps_primary_and_coguest_separately(self):
        day = date(2026, 12, 19)
        snap = datetime(2026, 12, 20, 16, 50, 0)
        base = common.batch("yxql", "隐序黔灵酒店", snap)
        item = {
            "stayNo": "S1", "orderNo": "CTRIP1", "statusName": "离店",
            "doorNo": "3312", "roomTypeName": "大床房", "realPrice": "199.50",
            "realCheckInTime": "2026-12-18 15:00:00", "realCheckOutTime": "2026-12-19 13:00:00",
            "channelName": "携程", "orderSource": "EX", "hourOrder": False,
        }
        detail = {
            "stayInfo": {
                "stayNo": "S1", "orderNo": "CTRIP1", "channelOrderNo": "998877", "mainGstId": 101, "mainGstName": "主客",
                "doorNo": "3312", "roomTypeName": "大床房", "realPrice": 199.5,
                "realInTime": "2026-12-18 15:00:00", "realOutTime": "2026-12-19 13:00:00",
                "contact": "主客", "contactTel": "13800001111", "channelName": "携程",
            },
            "stayGuestInfoList": [
                {"id": 101, "gstName": "主客", "credNo": "520102****1234", "mobile": "", "isDel": "0"},
                {"id": 102, "gstName": "同住人", "credNo": "520102****5678", "mobile": "13900002222", "isDel": "0"},
                {"id": 103, "gstName": "已删客人", "credNo": "", "mobile": "", "isDel": "1"},
            ],
        }
        rows = guest_report.build_guest_rows(item, detail, day, base)
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["order_id"] for r in rows], ["998877", "998877"])
        self.assertEqual([r["customer_name"] for r in rows], ["主客", "同住人"])
        self.assertEqual([r["main_checkin_person"] for r in rows], [1, 0])
        self.assertEqual([r["customer_mobile"] for r in rows], ["13800001111", "13900002222"])
        self.assertEqual(rows[0]["room_price"], Decimal("199.50"))
        self.assertEqual(rows[0]["checkin_type"], "全日房")

    def test_collect_skips_unfinished_audit_and_handles_zero_departures(self):
        snap = datetime(2026, 12, 20, 16, 50, 0)
        with patch.object(common, "authenticate", return_value={"hotel_name": "隐序黔灵酒店"}), \
             patch.object(common, "request_json", return_value={"nightAuditInfo": {"hotelDate": "2026-12-19"}}):
            self.assertIsNone(guest_report.collect("yxql", "u", "p", "隐序黔灵酒店", snap, clock=lambda: snap))

        with patch.object(common, "authenticate", return_value={"hotel_name": "隐序黔灵酒店"}), \
             patch.object(common, "request_json", side_effect=[
                 {"nightAuditInfo": {"hotelDate": "2026-12-20"}},
                 {"rowCount": 0, "orderInfoList": []},
             ]):
            self.assertEqual(guest_report.collect("yxql", "u", "p", "隐序黔灵酒店", snap, clock=lambda: snap), [])

        self.assertEqual(
            collection_schema.required_tables("pms_fetch", [("quhuhu", ROOT / "quhuhu_pms" / "guest_report.py", [])]),
            {"hotel_room_type_mapping", "jd02_guest_stay_detail"},
        )


if __name__ == "__main__":
    unittest.main()
