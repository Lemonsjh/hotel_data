"""去呼呼 JD01 预订明细分页、空结果、同单多间及窗口过滤单元测试。"""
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
from quhuhu_pms import booking_report, common


def _order(stay_no, order_no="CTRIP1001", *, channel_order_no="1001", arrival="2026-12-20 14:00:00", status="预订"):
    return {
        "stayNo": stay_no, "orderNo": order_no, "channelOrderNo": channel_order_no, "orderDate": "2026-12-19 15:23:58",
        "contact": "张三", "channelName": "携程", "memberCardType": "",
        "checkInDate": "2026-12-20 00:00:00", "checkOutDate": "2026-12-21 00:00:00",
        "realCheckInTime": arrival, "realCheckOutTime": "2026-12-21 14:00:00",
        "roomTypeName": "茶艺榻榻米大床房", "roomNum": 1, "bookingTypeName": "预付",
        "realPrice": "205.11", "statusName": status, "cutOffTime": "", "remark": "无烟房",
    }


class QuhuhuJd01Tests(unittest.TestCase):
    def test_collect_preserves_multi_room_same_order_and_handles_empty(self):
        snap = datetime(2026, 12, 20, 16, 30, 0)
        windows = [(date(2026, 11, 21), date(2026, 12, 20)), (date(2026, 12, 21), date(2027, 1, 19))]
        pages = [
            {"rowCount": 3, "orderInfoList": [_order("S1"), _order("S2"), _order("S3", order_no="261220001", channel_order_no="")]},
            {"rowCount": 0, "orderInfoList": []},
        ]
        with patch.object(common, "authenticate", return_value={"hotel_name": "隐序黔灵酒店", "hotel_no": "H123"}), \
             patch.object(common, "request_json", side_effect=pages) as req:
            rows = booking_report.collect("yxql", "u", "p", "隐序黔灵酒店", snap, windows, clock=lambda: snap)
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["order_id"] for r in rows], ["1001", "1001", "261220001"])
        self.assertEqual(rows[0]["room_price"], Decimal("205.11"))
        self.assertEqual(rows[0]["guest_source"], "携程")
        self.assertEqual(req.call_args_list[0].kwargs["params"], {"hotelNo": "H123"})

    def test_filters_out_of_window_and_rejects_total_drift(self):
        snap = datetime(2026, 12, 20, 16, 30, 0)
        base = common.batch("yxql", "隐序黔灵酒店", snap)
        out = booking_report.parse_booking_row(
            _order("S_OLD", arrival="2026-11-01 14:00:00"), date(2026, 12, 20), date(2027, 1, 19), base
        )
        self.assertIsNone(out)

        # 翻页过程中 rowCount 变化时拒写
        pages = [
            {"rowCount": 60, "orderInfoList": [_order(f"S{i}") for i in range(50)]},
            {"rowCount": 61, "orderInfoList": [_order("S50")]},
        ]
        with patch.object(common, "authenticate", return_value={"hotel_name": "隐序黔灵酒店", "hotel_no": "H123"}), \
             patch.object(common, "request_json", side_effect=pages):
            with self.assertRaisesRegex(ValueError, "翻页期间订单总数发生变化"):
                booking_report.collect(
                    "yxql", "u", "p", "隐序黔灵酒店", snap, [(date(2026, 12, 20), date(2027, 1, 19))], clock=lambda: snap
                )

    def test_collection_schema_maps_booking_report_to_jd01(self):
        tables = collection_schema.required_tables(
            "pms_fetch", [("quhuhu", ROOT / "quhuhu_pms" / "booking_report.py", [])]
        )
        self.assertEqual(tables, {"hotel_room_type_mapping", "jd01_booking_detail"})


if __name__ == "__main__":
    unittest.main()
