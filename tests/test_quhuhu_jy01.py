"""去呼呼 JY01 经营日报解析、跨年窗口、房型总计对账与落库单元测试。"""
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
from quhuhu_pms import daily_report


class _FakeCursor:
    def __init__(self, fetchall_queue=None):
        self.fetchall_queue = list(fetchall_queue or [])
        self.executed = []
        self.executemany_calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def executemany(self, sql, rows):
        self.executemany_calls.append((sql, list(rows)))

    def fetchall(self):
        return self.fetchall_queue.pop(0) if self.fetchall_queue else []


class _FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.committed = False
        self.rolled_back = False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        pass


def _day_item(md: str, *, all_r=37, rn="17.00", rev="4052.63", occ="45.95%", adr="238.39", revpar="109.53", sold=17, empty=19):
    return {
        "hotelDate": md,
        "roomsAll": all_r,
        "roomsInMaintenance": 1,
        "emptyRooms": empty,
        "roomsCheckedin": sold,
        "roomnights": rn,
        "totalRoomrate": rev,
        "averTotalRoomrate": adr,
        "rentRate": occ,
        "roomRevenues": revpar,
    }


class QuhuhuJy01Tests(unittest.TestCase):
    def test_parse_handles_year_crossing_and_verifies_summary_row(self):
        dates = [date(2026, 12, 30), date(2026, 12, 31), date(2027, 1, 1)]
        payload = {
            "reportList": [
                _day_item("12-30", all_r=37, rn="10.00", rev="2000.00", occ="27.03%", adr="200.00", revpar="54.05", sold=10, empty=26),
                _day_item("12-31", all_r=37, rn="20.00", rev="5000.00", occ="54.05%", adr="250.00", revpar="135.14", sold=20, empty=16),
                _day_item("01-01", all_r=37, rn="15.00", rev="3000.00", occ="40.54%", adr="200.00", revpar="81.08", sold=15, empty=21),
                _day_item("合计", all_r=111, rn="45.00", rev="10000.00", occ="40.54%", adr="222.22", revpar="90.09", sold=45, empty=63),
            ]
        }
        snapshot = datetime(2027, 1, 2, 8, 0, 0)
        rows = daily_report.parse_comprehensive_by_date(
            payload, dates, hotel_id="yxql", hotel_name="隐序黔灵酒店", snapshot=snapshot
        )
        self.assertEqual([r["business_date"] for r in rows], dates)
        self.assertEqual(rows[1]["room_revenue"], Decimal("5000.00"))
        self.assertEqual(rows[1]["occupancy_rate"], Decimal("54.05"))
        self.assertEqual(rows[1]["adr"], Decimal("250.00"))
        self.assertEqual(rows[1]["revpar"], Decimal("135.14"))
        self.assertEqual(rows[1]["sold_rooms"], 20)
        self.assertEqual(rows[1]["remaining_rooms"], 16)
        self.assertEqual(rows[1]["dimension_type"], "总营业指标")
        self.assertEqual(rows[1]["dimension_name"], "总营业指标")
        self.assertIsNone(rows[1]["room_type_id"])

    def test_parse_rejects_summary_mismatch_and_wrong_dates(self):
        dates = [date(2026, 12, 19)]
        bad_summary = {
            "reportList": [
                _day_item("12-19", rev="4052.63"),
                _day_item("合计", rev="4052.64"),
            ]
        }
        with self.assertRaisesRegex(ValueError, "表尾合计行 totalRoomrate 不一致"):
            daily_report.parse_comprehensive_by_date(
                bad_summary, dates, hotel_id="yxql", hotel_name="隐序黔灵酒店", snapshot=datetime(2026, 12, 20, 8, 0)
            )

        wrong_date = {"reportList": [_day_item("12-18"), _day_item("合计")]}
        with self.assertRaisesRegex(ValueError, "营业日顺序或范围不符"):
            daily_report.parse_comprehensive_by_date(
                wrong_date, dates, hotel_id="yxql", hotel_name="隐序黔灵酒店", snapshot=datetime(2026, 12, 20, 8, 0)
            )

    def test_room_type_total_reconciliation(self):
        latest = {
            "business_date": date(2026, 12, 19),
            "room_count": 37,
            "room_nights": Decimal("17.00"),
            "room_revenue": Decimal("4052.63"),
            "sold_rooms": 17,
            "remaining_rooms": 19,
        }
        good_rt = {
            "roomTypeStatList": [
                {"roomTypeName": "大床房", "roomsAll": 37},
                {
                    "roomTypeName": "总计",
                    "roomsAll": 37,
                    "roomnights": 17.0,
                    "totalRoomrate": 4052.63,
                    "roomsCheckedin": 17,
                    "emptyRooms": 19,
                },
            ]
        }
        daily_report.check_against_room_type_total(latest, good_rt)

        good_rt["roomTypeStatList"][1]["totalRoomrate"] = 4000.00
        with self.assertRaisesRegex(ValueError, "与房型日报在 2026-12-19 的 totalRoomrate 不一致"):
            daily_report.check_against_room_type_total(latest, good_rt)

    def test_collect_skips_when_night_audit_not_completed(self):
        from quhuhu_pms import common

        snapshot = datetime(2026, 12, 20, 5, 30, 0)
        with patch.object(common, "authenticate", return_value={"hotel_name": "隐序黔灵酒店"}), \
             patch.object(common, "request_json", return_value={"nightAuditInfo": {"hotelDate": "2026-12-19"}}) as req:
            result = daily_report.collect(
                "yxql", "user", "pass", "隐序黔灵酒店",
                initialized=True, snapshot=snapshot, clock=lambda: snapshot,
            )
        self.assertIsNone(result)
        req.assert_called_once()

    def test_sync_mysql_writes_and_cleans_history_in_one_transaction(self):
        snapshot = datetime(2026, 12, 20, 15, 55, 0)
        rows = daily_report.parse_comprehensive_by_date(
            {"reportList": [_day_item("12-19"), _day_item("合计")]},
            [date(2026, 12, 19)],
            hotel_id="yxql",
            hotel_name="隐序黔灵酒店",
            snapshot=snapshot,
        )
        cur = _FakeCursor(fetchall_queue=[[]])
        conn = _FakeConnection(cur)
        with patch.object(daily_report, "cleanup_history") as cleanup:
            daily_report.sync_mysql(rows, connection=conn)
        self.assertTrue(conn.committed)
        self.assertFalse(conn.rolled_back)
        self.assertEqual(len(cur.executemany_calls), 1)
        sql, inserted = cur.executemany_calls[0]
        self.assertIn("jy01_hotel_statistics_daily", sql)
        self.assertEqual(len(inserted), 1)
        cleanup.assert_called_once_with(cur, "jy01_hotel_statistics_daily", "yxql", "PMS（去呼呼）", snapshot)

    def test_collection_schema_maps_quhuhu_daily_report_to_jy01(self):
        tables = collection_schema.required_tables(
            "pms_fetch", [("quhuhu", ROOT / "quhuhu_pms" / "daily_report.py", [])]
        )
        self.assertEqual(tables, {"hotel_room_type_mapping", "jy01_hotel_statistics_daily"})


if __name__ == "__main__":
    unittest.main()
