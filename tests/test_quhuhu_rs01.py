"""去呼呼 RS01 房费明细解析、冲调流水区分、JY01 逐日对账单元测试。"""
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
from quhuhu_pms import common, revenue_report


class QuhuhuRs01Tests(unittest.TestCase):
    def test_build_revenue_rows_handles_adjustments_and_reconciles_with_jy01(self):
        day = date(2026, 12, 8)
        snap = datetime(2026, 12, 20, 16, 45, 0)
        fee_codes = {"1001", "1002", "1003", "1004", "1005"}
        accounts = {
            "accountsList": [
                {
                    "accountsName": "夜审房费",
                    "transferList": [{
                        "stayNo": "S1", "accountsCode": "1001", "accountsItemName": "夜审房费",
                        "money": 300.0, "createDate": "2026-12-08", "createTime": "2026-12-09 06:00:00",
                        "guestName": "张三", "channelName": "携程", "creatorName": "系统", "doorNo": "3301",
                    }],
                },
                {
                    "accountsName": "加收全天",
                    "transferList": [{
                        "stayNo": "S1", "accountsCode": "1003", "accountsItemName": "加收全天",
                        "money": 200.0, "createDate": "2026-12-08", "createTime": "2026-12-08 18:00:00",
                        "guestName": "张三", "channelName": "携程", "creatorName": "前台", "doorNo": "3301",
                    }],
                },
                {
                    "accountsName": "手工房费",
                    "transferList": [
                        {
                            "stayNo": "S2", "accountsCode": "1005", "accountsItemName": "手工房费",
                            "money": -100.0, "createDate": "2026-12-08", "createTime": "2026-12-09 00:47:29",
                            "guestName": "李四", "channelName": "美团酒店", "creatorName": "前台", "doorNo": "3302",
                        },
                        {
                            "stayNo": "S2", "accountsCode": "1005", "accountsItemName": "手工房费",
                            "money": 100.0, "createDate": "2026-12-08", "createTime": "2026-12-09 00:52:54",
                            "guestName": "李四", "channelName": "美团酒店", "creatorName": "前台", "doorNo": "3302",
                        },
                        {
                            "stayNo": "S2", "accountsCode": "1005", "accountsItemName": "手工房费",
                            "money": 100.0, "createDate": "2026-12-08", "createTime": "2026-12-09 00:52:55",
                            "guestName": "李四", "channelName": "美团酒店", "creatorName": "前台", "doorNo": "3302",
                        },
                    ],
                },
                # 非房费科目必须忽略
                {
                    "accountsName": "小商品",
                    "transferList": [{
                        "stayNo": "S1", "accountsCode": "1006", "accountsItemName": "小商品",
                        "money": 25.0, "createDate": "2026-12-08", "doorNo": "3301",
                    }],
                },
            ]
        }
        stays = {
            "S1": {"orderNo": "CTRIP1", "channelOrderNo": "112815", "roomTypeName": "大床房",
                   "realCheckInTime": "2026-12-08 14:00:00", "realCheckOutTime": "2026-12-09 14:00:00",
                   "bookingTypeName": "预付", "realPrice": "300.00"},
            "S2": {"orderNo": "261208002", "channelOrderNo": "", "roomTypeName": "双床房",
                   "checkInTime": "2026-12-08 15:00", "checkOutTime": "2026-12-09 12:00", "realPrice": "100.00"},
        }
        jy01 = {day: {"room_revenue": Decimal("600.00"), "room_nights": Decimal("2.00")}}
        rows = revenue_report.build_revenue_rows(
            accounts, fee_codes, stays, jy01, [day], hotel_id="yxql", hotel_name="隐序黔灵酒店", snapshot=snap
        )
        self.assertEqual(len(rows), 5)
        self.assertEqual({r["order_id"] for r in rows}, {"112815", "261208002"})
        self.assertEqual(sum(r["room_fee"] for r in rows), Decimal("600.00"))
        self.assertEqual(sum(r["room_nights"] for r in rows), Decimal("2.00"))
        manual = [r for r in rows if r["charge_subject"] == "手工房费"]
        self.assertEqual([r["source_payment_id"] for r in manual], ["S2#1", "S2#2", "S2#3"])
        self.assertEqual([r["room_fee"] for r in manual], [Decimal("-100.00"), Decimal("100.00"), Decimal("100.00")])

        # 金额不符直接拒写
        bad_jy = {day: {"room_revenue": Decimal("601.00"), "room_nights": Decimal("2.00")}}
        with self.assertRaisesRegex(ValueError, "房费与 JY01 不符"):
            revenue_report.build_revenue_rows(
                accounts, fee_codes, stays, bad_jy, [day], hotel_id="yxql", hotel_name="隐序黔灵酒店", snapshot=snap
            )

    def test_collect_skips_when_audit_pending_and_schema_maps_rs01(self):
        snap = datetime(2026, 12, 20, 16, 45, 0)
        with patch.object(common, "authenticate", return_value={"hotel_name": "隐序黔灵酒店"}), \
             patch.object(common, "request_json", return_value={"nightAuditInfo": {"hotelDate": "2026-12-19"}}):
            self.assertIsNone(
                revenue_report.collect("yxql", "u", "p", "隐序黔灵酒店", initialized=True, snapshot=snap, clock=lambda: snap)
            )
        self.assertEqual(
            collection_schema.required_tables("pms_fetch", [("quhuhu", ROOT / "quhuhu_pms" / "revenue_report.py", [])]),
            {"hotel_room_type_mapping", "rs01_room_revenue_daily"},
        )


if __name__ == "__main__":
    unittest.main()
