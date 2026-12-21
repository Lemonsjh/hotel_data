"""去呼呼当天房型预测与小时房态组装、对账、落库单元测试。"""
from __future__ import annotations

import sys
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "OTA采集服务"
for p in (str(ROOT), str(SERVICE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import collection_schema
from quhuhu_pms import collector as room_status, storage


class _FakeCursor:
    def __init__(self, fetchall_queue=None, fetchone_queue=None):
        self.fetchall_queue = list(fetchall_queue or [])
        self.fetchone_queue = list(fetchone_queue or [])
        self.executed: list[tuple[str, object]] = []
        self.executemany_calls: list[tuple[str, list[dict]]] = []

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

    def fetchone(self):
        return self.fetchone_queue.pop(0) if self.fetchone_queue else None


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


class QuhuhuRoomStatusTests(unittest.TestCase):
    def _sample_inputs(self):
        stay_date = date(2026, 12, 18)
        snapshot = datetime(2026, 12, 18, 17, 15, 0)
        rooms = [
            {"roomNo": "R1", "roomTypeNo": "RT1", "roomTypeName": "观景大床房"},
            {"roomNo": "R2", "roomTypeNo": "RT1", "roomTypeName": "观景大床房"},
            {"roomNo": "R3", "roomTypeNo": "RT1", "roomTypeName": "观景大床房"},
            {"roomNo": "R4", "roomTypeNo": "RT2", "roomTypeName": "豪华双床房"},
            {"roomNo": "R5", "roomTypeNo": "RT2", "roomTypeName": "豪华双床房"},
        ]
        room_type_counts = [
            {"roomTypeNo": "RT1", "roomTypeName": "观景大床房", "canBooking": 1, "overBooking": 0},
            {"roomTypeNo": "RT2", "roomTypeName": "豪华双床房", "canBooking": 1, "overBooking": 0},
        ]
        orders = [
            # RT1: 1 在住 (227.29) + 1 预抵 (200.00)
            {
                "stayNo": "S1", "roomTypeNo": "RT1", "orderStatus": 4,
                "realInDate": "2026-12-17", "realOutDate": "2026-12-19",
                "realPrice": "227.29", "hourRoom": False,
            },
            {
                "stayNo": "S2", "roomTypeNo": "RT1", "orderStatus": 1,
                "realInDate": "2026-12-18", "realOutDate": "2026-12-19",
                "realPrice": "200.00", "hourRoom": False,
            },
            # 已离店单不计入
            {
                "stayNo": "S_OUT", "roomTypeNo": "RT1", "orderStatus": 8,
                "realInDate": "2026-12-17", "realOutDate": "2026-12-18",
                "realPrice": "180.00", "hourRoom": False,
            },
            # 钟点房不占过夜房量
            {
                "stayNo": "S_HOUR", "roomTypeNo": "RT1", "orderStatus": 4,
                "realInDate": "2026-12-18", "realOutDate": "2026-12-19",
                "realPrice": "99.00", "hourRoom": True,
            },
            # 明日预抵不计入今日
            {
                "stayNo": "S_NEXT", "roomTypeNo": "RT2", "orderStatus": 1,
                "realInDate": "2026-12-19", "realOutDate": "2026-12-20",
                "realPrice": "300.00", "hourRoom": False,
            },
        ]
        # RT2 有 1 间维修停用（stopStatus=136 含 endDate，支持毫秒时间戳）
        stop_uses = [
            {"id": 1, "roomNo": "R4", "beginDate": 1797523200000, "endDate": 1797523200000, "stopStatus": 136},
            # 另一条已结束的锁房（非 136 不含 endDate）不应生效
            {"id": 2, "roomNo": "R5", "beginDate": "2026-12-17", "endDate": "2026-12-18", "stopStatus": 64},
        ]
        hotel_inventories = [{"date": "2026-12-18", "roomCount": 2}]
        rental_rate = {"roomNum": 5, "checkInNum": 1}
        return dict(
            rooms=rooms,
            room_type_counts=room_type_counts,
            orders=orders,
            stop_uses=stop_uses,
            hotel_inventories=hotel_inventories,
            rental_rate=rental_rate,
            unassigned_entries=[],
            stay_date=stay_date,
            snapshot=snapshot,
            hotel_id="H001",
            hotel_name="去呼呼测试酒店",
        )

    def test_build_room_status_rows_reconciles_and_computes_rates(self):
        rows = room_status.build_room_status_rows(**self._sample_inputs())
        self.assertEqual(len(rows), 2)
        by_id = {r["pms_room_type_id"]: r for r in rows}

        rt1 = by_id["RT1"]
        self.assertEqual(rt1["total_rooms"], Decimal("3.0000"))
        self.assertEqual(rt1["available_rooms"], Decimal("1.0000"))
        self.assertEqual(rt1["occupied_rooms"], Decimal("2.0000"))
        self.assertEqual(rt1["overbooking_rooms"], Decimal("0.0000"))
        self.assertEqual(rt1["room_revenue"], Decimal("427.2900"))
        self.assertEqual(rt1["adr"], Decimal("213.6450"))
        self.assertEqual(rt1["revpar"], Decimal("142.4300"))
        self.assertEqual(rt1["source_platform"], "PMS（去呼呼）")
        self.assertEqual(rt1["snapshot_hour"], datetime(2026, 12, 18, 17, 0, 0))

        rt2 = by_id["RT2"]
        self.assertEqual(rt2["total_rooms"], Decimal("2.0000"))
        self.assertEqual(rt2["available_rooms"], Decimal("1.0000"))
        self.assertEqual(rt2["occupied_rooms"], Decimal("0.0000"))
        self.assertEqual(rt2["room_revenue"], Decimal("0.0000"))
        self.assertEqual(rt2["adr"], Decimal("0.0000"))
        self.assertEqual(rt2["revpar"], Decimal("0.0000"))

    def test_unassigned_booking_and_overbooking_reconcile(self):
        data = self._sample_inputs()
        # RT2: total=2, stop_use=1, unassigned=2 -> overbooking=1, available=0
        data["room_type_counts"][1] = {
            "roomTypeNo": "RT2", "roomTypeName": "豪华双床房", "canBooking": 0, "overBooking": 1,
        }
        data["hotel_inventories"] = [{"date": "2026-12-18", "roomCount": 1}]
        data["unassigned_entries"] = [
            ({"stayNo": "S_U1", "roomTypeNo": "RT2", "roomNum": 2, "hourRoom": False}, Decimal("260.00"))
        ]
        rows = room_status.build_room_status_rows(**data)
        rt2 = {r["pms_room_type_id"]: r for r in rows}["RT2"]
        self.assertEqual(rt2["occupied_rooms"], Decimal("2.0000"))
        self.assertEqual(rt2["overbooking_rooms"], Decimal("1.0000"))
        self.assertEqual(rt2["room_revenue"], Decimal("520.0000"))
        self.assertEqual(rt2["adr"], Decimal("260.0000"))
        self.assertEqual(rt2["revpar"], Decimal("260.0000"))

    def test_reconciliation_rejects_inconsistent_counts(self):
        # 1. Total rooms mismatch vs rentalRateInfo
        data = self._sample_inputs()
        data["rental_rate"] = {"roomNum": 6}
        with self.assertRaisesRegex(ValueError, "总房数不一致"):
            room_status.build_room_status_rows(**data)

        # 2. Available sum mismatch vs hotelInventories
        data = self._sample_inputs()
        data["hotel_inventories"] = [{"date": "2026-12-18", "roomCount": 3}]
        with self.assertRaisesRegex(ValueError, "当日可售数不一致"):
            room_status.build_room_status_rows(**data)

        # 3. Per-room-type conservation broken
        data = self._sample_inputs()
        data["orders"].pop(0)  # RT1 occupied drops from 2 to 1 while canBooking still 1
        with self.assertRaisesRegex(ValueError, "房量不守恒"):
            room_status.build_room_status_rows(**data)

    def test_sync_mysql_writes_both_tables_with_exact_pms_quhuhu_mapping(self):
        rows = room_status.build_room_status_rows(**self._sample_inputs())
        cursor = _FakeCursor(
            fetchall_queue=[
                [],  # existing hourly rows
                [("观景大床房", "STD_KING"), ("豪华双床房", "STD_TWIN")],  # mapping aliases
            ],
            fetchone_queue=[None],  # no newer forecast
        )
        conn = _FakeConnection(cursor)
        with patch.object(storage, "cleanup_history") as cleanup:
            storage.sync_mysql(rows, connection=conn)
        self.assertTrue(conn.committed)
        self.assertFalse(conn.rolled_back)
        self.assertEqual(len(cursor.executemany_calls), 2)
        forecast_sql, forecast_rows = cursor.executemany_calls[0]
        hourly_sql, hourly_rows = cursor.executemany_calls[1]
        self.assertIn("pms_room_type_forecast", forecast_sql)
        self.assertIn("pms_room_type_hourly_status", hourly_sql)
        self.assertEqual({r["room_type_name"]: r["room_type_id"] for r in forecast_rows},
                         {"观景大床房": "STD_KING", "豪华双床房": "STD_TWIN"})
        self.assertEqual({r["room_type_name"]: r["room_type_id"] for r in hourly_rows},
                         {"观景大床房": "STD_KING", "豪华双床房": "STD_TWIN"})
        cleanup.assert_called_once_with(
            cursor, "pms_room_type_hourly_status", "H001", "PMS（去呼呼）", rows[0]["snapshot_time"]
        )

    def test_sync_mysql_rejects_other_pms_conflict_and_rolls_back(self):
        rows = room_status.build_room_status_rows(**self._sample_inputs())
        cursor = _FakeCursor(
            fetchall_queue=[
                [("RT1", "PMS（北斗星）", datetime(2026, 12, 18, 17, 10, 0))],
            ],
        )
        conn = _FakeConnection(cursor)
        with self.assertRaisesRegex(ValueError, "已有其他 PMS 数据"):
            storage.sync_mysql(rows, connection=conn)
        self.assertFalse(conn.committed)
        self.assertTrue(conn.rolled_back)

    def test_collection_schema_maps_quhuhu_collector_to_both_room_tables(self):
        tables = collection_schema.required_tables(
            "pms_fetch", [("quhuhu", ROOT / "quhuhu_pms" / "collector.py", [])]
        )
        self.assertEqual(
            tables,
            {"hotel_room_type_mapping", "pms_room_type_forecast", "pms_room_type_hourly_status"},
        )


if __name__ == "__main__":
    unittest.main()
