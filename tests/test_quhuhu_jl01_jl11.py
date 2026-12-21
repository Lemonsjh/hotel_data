"""去呼呼 JL01 房型日报与 JL11 近 30 日房型汇总单元测试。"""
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
from quhuhu_pms import classification_report, common, room_performance_report


def _rt_payload():
    return {
        "roomTypeStatList": [
            {"roomTypeName": "大床房", "roomsAll": 60, "roomnights": 36.0, "totalRoomrate": 12998.24, "roomsCheckedin": 35},
            {"roomTypeName": "双床房", "roomsAll": 60, "roomnights": 16.0, "totalRoomrate": 3052.10, "roomsCheckedin": 16},
            {"roomTypeName": "总计", "roomsAll": 120, "roomnights": 52.0, "totalRoomrate": 16050.34, "roomsCheckedin": 51},
        ]
    }


def _jy01_payload():
    return {"reportList": [{"hotelDate": "合计", "roomsAll": 120, "roomnights": 52.0, "totalRoomrate": "16050.34"}]}


class QuhuhuJl01Jl11Tests(unittest.TestCase):
    def test_parse_room_type_stats_and_reconciliation(self):
        rows = room_performance_report.parse_room_type_stats(
            _rt_payload(), (120, Decimal("52.00"), Decimal("16050.34")), "JL11"
        )
        self.assertEqual(len(rows), 2)
        king = rows[0]
        self.assertEqual(king["occupancy_rate"], Decimal("60.00"))
        self.assertEqual(king["overnight_room_count"], 35)
        self.assertEqual(king["overnight_occupancy_rate"], Decimal("58.33"))
        self.assertEqual(king["adr"], Decimal("361.06"))
        self.assertEqual(king["revpar"], Decimal("216.64"))

        # JY01 合计不一致直接拒写
        with self.assertRaisesRegex(ValueError, "不一致"):
            room_performance_report.parse_room_type_stats(
                _rt_payload(), (120, Decimal("51.00"), Decimal("16050.34")), "JL11"
            )

    def test_room_type_id_map_prefers_valid_over_disabled(self):
        mapping = room_performance_report.room_type_id_map([
            {"roomTypeName": "大床房", "roomTypeNo": "OLD_ID", "isValid": False},
            {"roomTypeName": "大床房", "roomTypeNo": "NEW_ID", "isValid": True},
            {"roomTypeName": "历史房型", "roomTypeNo": "HIST_ID", "isValid": False},
        ])
        self.assertEqual(mapping, {"大床房": "NEW_ID", "历史房型": "HIST_ID"})

    def test_jl01_and_jl11_collect_and_skip_when_audit_pending(self):
        snap = datetime(2026, 12, 20, 16, 0, 0)
        with patch.object(common, "authenticate", return_value={"hotel_name": "隐序黔灵酒店"}), \
             patch.object(common, "request_json", return_value={"nightAuditInfo": {"hotelDate": "2026-12-19"}}):
            self.assertIsNone(room_performance_report.collect("yxql", "u", "p", "隐序黔灵酒店", snap, clock=lambda: snap))
            self.assertIsNone(classification_report.collect("yxql", "u", "p", "隐序黔灵酒店", snap, clock=lambda: snap))

        jl01_resps = [
            {"nightAuditInfo": {"hotelDate": "2026-12-20"}},
            [{"roomTypeName": "大床房", "roomTypeNo": "RT1", "isValid": True},
             {"roomTypeName": "双床房", "roomTypeNo": "RT2", "isValid": True}],
            _jy01_payload(),
            _rt_payload(),
        ]
        with patch.object(common, "authenticate", return_value={"hotel_name": "隐序黔灵酒店"}), \
             patch.object(common, "request_json", side_effect=jl01_resps):
            jl01_rows = room_performance_report.collect("yxql", "u", "p", "隐序黔灵酒店", snap, clock=lambda: snap)
        self.assertEqual([r["pms_rate_room_type_id"] for r in jl01_rows], ["RT1", "RT2"])
        self.assertEqual(jl01_rows[0]["business_date"], date(2026, 12, 19))

        jl11_resps = [{"nightAuditInfo": {"hotelDate": "2026-12-20"}}, _jy01_payload(), _rt_payload()]
        with patch.object(common, "authenticate", return_value={"hotel_name": "隐序黔灵酒店"}), \
             patch.object(common, "request_json", side_effect=jl11_resps):
            jl11_rows = classification_report.collect("yxql", "u", "p", "隐序黔灵酒店", snap, clock=lambda: snap)
        self.assertEqual(len(jl11_rows), 2)
        self.assertEqual((jl11_rows[0]["period_start"], jl11_rows[0]["period_end"]), (date(2026, 11, 20), date(2026, 12, 19)))
        self.assertEqual(jl11_rows[0]["section"], "summary")

    def test_collection_schema_maps_jl01_and_jl11(self):
        self.assertEqual(
            collection_schema.required_tables("pms_fetch", [("quhuhu", ROOT / "quhuhu_pms" / "room_performance_report.py", [])]),
            {"hotel_room_type_mapping", "jl01_room_type_performance_daily"},
        )
        self.assertEqual(
            collection_schema.required_tables("pms_fetch", [("quhuhu", ROOT / "quhuhu_pms" / "classification_report.py", [])]),
            {"hotel_room_type_mapping", "jl11_room_type_classification"},
        )


if __name__ == "__main__":
    unittest.main()
