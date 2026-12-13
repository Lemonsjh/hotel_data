import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from bdx_pms import room_performance_storage as storage
from tests.test_meituan_pms_retention import Database


class RoomPerformanceDatabase(Database):
    KEYS = {**Database.KEYS, storage.TABLE: "hotel_id,business_date,room_type_name"}


class RoomPerformanceStorageTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = datetime(2026, 12, 2, 18)
        self.yesterday, self.last_year = storage.collection_dates(self.snapshot.date())
        self.db = RoomPerformanceDatabase(storage.TABLE, self.row(self.yesterday))
        self.addCleanup(self.db.db.close)

    def row(self, day, **overrides):
        return {
            "hotel_id": "test", "hotel_name": "测试酒店", "source_platform": storage.SOURCE,
            "business_date": day, "room_type_name": "King", "pms_rate_room_type_id": "01",
            "room_nights": 2, "occupancy_rate": 50, "room_revenue": 100, "adr": 50, "revpar": 25,
            "snapshot_time": self.snapshot, **overrides,
        }

    def test_business_dates_cross_year_and_handle_leap_day(self):
        self.assertEqual(storage.collection_dates(date(2024, 3, 1)), [date(2024, 2, 29), date(2023, 2, 28)])
        self.assertEqual(storage.collection_dates(date(2026, 1, 1)), [date(2025, 12, 31), date(2024, 12, 31)])

    def test_replace_present_day_only_with_exact_room_alias_and_400_day_cutoff(self):
        cutoff = self.snapshot.date() - timedelta(days=399)
        expired = cutoff - timedelta(days=1)
        for row in (
            self.row(self.yesterday, room_type_name="Obsolete"),
            self.row(self.last_year, room_revenue=40),
            self.row(cutoff),
            self.row(expired),
            self.row(expired, hotel_id="other"),
            self.row(expired, source_platform="PMS（美团）", room_type_name="Other"),
        ):
            self.db.seed(storage.TABLE, row)
        self.db.db.executemany("INSERT INTO hotel_room_type_mapping VALUES (?, ?, 1, '', ?, ?)",
                               [("test", "pms_bdx", "King", "right"), ("test", "pms_bdx", "KING", "wrong-case"),
                                ("test", "pms_meituan", "King", "wrong-source")])
        self.db.commit()
        storage.sync_mysql([self.row(self.yesterday)], self.db)
        results = self.db.db.execute(f"SELECT hotel_id,source_platform,business_date,room_type_name,room_type_id,room_revenue "
                                     f"FROM `{storage.TABLE}`").fetchall()
        self.assertCountEqual(results, [
            ("test", storage.SOURCE, str(self.yesterday), "King", "right", "100"),
            ("test", storage.SOURCE, str(self.last_year), "King", None, "40"),
            ("test", storage.SOURCE, str(cutoff), "King", None, "100"),
            ("other", storage.SOURCE, str(expired), "King", None, "100"),
            ("test", "PMS（美团）", str(expired), "Other", None, "100"),
        ])

    def test_cross_source_stale_and_failed_inserts_preserve_target_date(self):
        self.db.seed(storage.TABLE, self.row(self.yesterday, source_platform="PMS（美团）"))
        with self.assertRaisesRegex(ValueError, "其他 PMS"):
            storage.sync_mysql([self.row(self.yesterday)], self.db)
        self.assertEqual(len(self.db.contents(storage.TABLE)), 1)

        stamp = self.snapshot + timedelta(minutes=1)
        self.db.db.execute(f"UPDATE `{storage.TABLE}` SET source_platform=?, snapshot_time=?",
                           (storage.SOURCE, stamp.isoformat(sep=" ")))
        self.db.commit()
        with self.assertRaisesRegex(ValueError, "已有更新"):
            storage.sync_mysql([self.row(self.yesterday)], self.db)

        with patch.object(self.db, "executemany", side_effect=RuntimeError("insert failed")):
            with self.assertRaisesRegex(RuntimeError, "insert failed"):
                storage.sync_mysql([self.row(self.yesterday, snapshot_time=stamp)], self.db)
        saved = self.db.db.execute(f"SELECT snapshot_time FROM `{storage.TABLE}`").fetchall()
        self.assertEqual(saved, [(stamp.isoformat(sep=" "),)])

    def test_shared_writer_uses_selected_pms_mapping_source(self):
        self.db.db.executemany("INSERT INTO hotel_room_type_mapping VALUES (?, ?, 1, '', ?, ?)",
                               [("test", "pms_bdx", "King", "bdx"), ("test", "pms_xuanzhu", "King", "xz")])
        self.db.commit()
        source = "PMS（选住）"
        storage.sync_mysql([self.row(self.yesterday, source_platform=source)], self.db,
                           source=source, mapping_platform="pms_xuanzhu")
        result = self.db.db.execute(f"SELECT source_platform,room_type_id FROM `{storage.TABLE}`").fetchall()
        self.assertEqual(result, [(source, "xz")])
