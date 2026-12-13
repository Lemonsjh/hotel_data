import sys
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "yolo_pms"))
import yolo_jl11_data as jl11
import yolo_room_status_data as room_status


class YoloRoomIntegrityTests(unittest.TestCase):
    config = SimpleNamespace(hotel_id="test-hotel", hotel_name="示例酒店")
    moment = datetime(2026, 12, 4, 13)
    room = {"room_no": "101", "room_type_name": "标间", "inhouse_count": "0", "reserved_count": "0"}

    def collect_status(self, rooms, revenue, moment=None):
        with (
            patch.object(sys, "argv", ["collector"]),
            patch.object(room_status, "fetch_room_type_ids", return_value=({"标间": "1"}, {})),
            patch.object(room_status, "query", side_effect=[rooms, revenue, []]) as query,
            patch.object(room_status, "sync_snapshot", return_value=1) as sync,
            patch.object(room_status, "save_output"),
        ):
            summary = room_status.collect(self.config, moment or self.moment)
        return summary, sync, query.call_args_list[0].args[0]

    def test_status_counts_inhouse_and_reserved_rooms_once(self):
        rooms = [
            self.room,
            {**self.room, "room_no": "102", "inhouse_count": "1"},
            {**self.room, "room_no": "103", "reserved_count": "2"},
            {**self.room, "room_no": "104", "inhouse_count": "1", "reserved_count": "1"},
        ]
        revenue = [{"room_type_name": "标间", "room_nights": "2", "room_revenue": "180", "charge_count": "2"}]
        summary, sync, sql = self.collect_status(rooms, revenue, datetime(2026, 12, 5, 4, 59))

        self.assertIn("o4.F_KeyId = s.F_RoomNo and o4.F_Status = '预订'", sql)
        self.assertIn("o4.F_BeginDateTime >= '2026-12-04 05:00:00'", sql)
        self.assertIn("o4.F_BeginDateTime < '2026-12-05 05:00:00'", sql)
        self.assertEqual((summary["inhouse_rooms"], summary["reserved_rooms"], summary["sold_rooms"]), (2, 2, 3))
        row = summary["rows"][0]
        self.assertEqual((row["occupied_rooms"], row["available_rooms"], row["adr"]), (3, 1, 90))
        sync.assert_called_once_with(summary["rows"], self.config)

    def test_unmapped_room_preserves_both_previous_snapshots(self):
        summary, sync, _ = self.collect_status([
            self.room, {**self.room, "room_no": "102", "room_type_name": "无映射房型", "inhouse_count": "1"},
        ], [])

        self.assertTrue(summary["incomplete"])
        self.assertEqual(summary["source_room_count"], 2)
        self.assertEqual(summary["room_count"], 1)
        sync.assert_not_called()

    def test_invalid_revenue_is_unknown_while_no_transactions_are_zero(self):
        malformed = {"room_type_name": "标间", "room_nights": "1", "room_revenue": "", "charge_count": "1"}
        summary, sync, _ = self.collect_status([self.room], [malformed])
        self.assertTrue(summary["incomplete"])
        for field in ("room_revenue", "adr", "revpar"):
            self.assertIsNone(summary["rows"][0][field])
        sync.assert_not_called()

        summary, sync, _ = self.collect_status([self.room], [])
        self.assertFalse(summary["incomplete"])
        self.assertEqual(summary["rows"][0]["room_revenue"], Decimal(0))
        self.assertEqual(summary["rows"][0]["revpar"], Decimal(0))
        sync.assert_called_once()

    def test_jl11_keeps_historical_type_without_current_inventory(self):
        historical = {"room_type_name": "旧房型", "room_nights": "6", "room_revenue": "600", "hotel_rooms": "1"}
        start, end = jl11.report_window(self.moment.date())
        rows, stats = jl11.build_rows([historical], {"标间": 1}, self.config, self.moment, start, end)

        self.assertEqual(stats["issues"]["skipped_total"], 0)
        self.assertEqual(rows[0]["room_nights"], Decimal(6))
        self.assertEqual(rows[0]["room_revenue"], Decimal(600))
        self.assertEqual(rows[0]["average_room_price"], Decimal(100))
        for field in ("room_count", "occupancy_rate", "revpar", "overnight_occupancy_rate"):
            self.assertIsNone(rows[0][field])

    def test_jl11_malformed_batch_preserves_previous_summary(self):
        record = {"room_type_name": "标间", "room_nights": "2", "room_revenue": "200", "hotel_rooms": "1"}
        malformed = {**record, "room_type_name": "旧房型", "room_revenue": "无数据"}
        duplicate = {**self.room}
        scenarios = (([record, malformed], [self.room]), ([record, record], [self.room]),
                     ([record], [self.room, duplicate]))
        for records, rooms in scenarios:
            with (
                self.subTest(records=records, rooms=rooms),
                patch.object(sys, "argv", ["collector"]),
                patch.object(jl11, "fetch_summary", return_value=records),
                patch.object(jl11, "fetch_rooms", return_value=rooms),
                patch.object(jl11, "replace_batch") as write,
                patch.object(jl11, "save_output"),
            ):
                self.assertTrue(jl11.collect(self.config, self.moment)["incomplete"])
                write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
