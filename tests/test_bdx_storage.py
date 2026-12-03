import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from bdx_pms import storage
from tests.test_meituan_pms_retention import Database


class RoomDatabase(Database):
    def fetchall(self):
        rows = super().fetchall()
        if self.query.startswith("SELECT pms_room_type_id, source_platform, snapshot_time"):
            return [(room_id, source, datetime.fromisoformat(stamp)) for room_id, source, stamp in rows]
        return rows

    def fetchone(self):
        return self.result.fetchone()


class BdxStorageTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = datetime(2026, 12, 2, 14, 23)
        self.row = {
            "hotel_id": "test", "hotel_name": "测试酒店", "source_platform": storage.SOURCE,
            "snapshot_time": self.snapshot, "snapshot_hour": datetime(2026, 12, 2, 14),
            "stay_date": date(2026, 12, 2), "pms_room_type_id": "01", "room_type_name": "King",
            "total_rooms": 10, "available_rooms": 6, "occupied_rooms": 4, "overbooking_rooms": 0,
            "room_revenue": None, "adr": None, "revpar": None,
        }
        self.db = RoomDatabase(storage.HOURLY, self.row)
        self.addCleanup(self.db.db.close)

    def put_mapping(self, hotel, source, name, room_id):
        self.db.db.execute("INSERT INTO hotel_room_type_mapping VALUES (?, ?, 1, '', ?, ?)",
                           (hotel, source, name, room_id))
        self.db.commit()

    def test_forecast_is_replaced_hours_are_retained_and_alias_is_exact(self):
        other_source = "PMS（美团）"
        self.db.seed(storage.FORECAST, {**self.row, "source_platform": other_source,
                                       "stay_date": self.row["stay_date"] - timedelta(days=1),
                                       "snapshot_time": self.snapshot - timedelta(days=1)})
        self.db.seed(storage.HOURLY, {**self.row, "source_platform": other_source, "pms_room_type_id": "02",
                                     "snapshot_hour": datetime(2000, 1, 1)})
        self.db.seed(storage.HOURLY, {**self.row, "snapshot_hour": datetime(2000, 1, 1)})
        self.put_mapping("test", "pms_bdx", "King", "mapped")
        self.put_mapping("test", "pms_bdx", "KING", "other-case")
        self.put_mapping("test", "pms_meituan", "King", "other-source")
        self.put_mapping("other", "pms_bdx", "King", "other-hotel")

        storage.sync_mysql([self.row], self.db)
        storage.sync_mysql([self.row], self.db)

        self.assertEqual(self.db.db.execute(f"SELECT source_platform, stay_date, room_type_id, room_revenue "
                                           f"FROM `{storage.FORECAST}`").fetchall(),
                         [(storage.SOURCE, "2026-12-02", "mapped", None)])
        self.assertCountEqual(self.db.db.execute(f"SELECT source_platform, snapshot_hour, room_type_id "
                                                f"FROM `{storage.HOURLY}`").fetchall(),
                              [(other_source, "2000-01-01 00:00:00", None),
                               (storage.SOURCE, "2026-12-02 14:00:00", "mapped")])

    def test_conflicting_hour_or_newer_forecast_leaves_existing_data_intact(self):
        conflict_row = {**self.row, "source_platform": "PMS（美团）"}
        self.db.seed(storage.HOURLY, conflict_row)
        with self.assertRaisesRegex(ValueError, "其他 PMS"):
            storage.sync_mysql([self.row], self.db)
        self.assertEqual(len(self.db.contents(storage.HOURLY)), 1)
        self.assertEqual(self.db.contents(storage.FORECAST), [])

        self.db.db.execute(f"DELETE FROM `{storage.HOURLY}`")
        newer_row = {**self.row, "snapshot_time": self.snapshot + timedelta(minutes=1)}
        for table in (storage.HOURLY, storage.FORECAST):
            with self.subTest(table=table):
                self.db.seed(table, newer_row)
                with self.assertRaisesRegex(ValueError, "已有更新"):
                    storage.sync_mysql([self.row], self.db)
                self.assertEqual(len(self.db.contents(table)), 1)
                self.db.db.execute(f"DELETE FROM `{table}`")
                self.db.db.commit()

    def test_hourly_insert_failure_rolls_back_both_tables(self):
        self.db.seed(storage.FORECAST, self.row)
        self.db.seed(storage.HOURLY, self.row)
        insert = self.db.executemany

        def fail_hourly(sql, rows):
            if sql.startswith(f"INSERT INTO `{storage.HOURLY}`"):
                raise RuntimeError("hourly insert failed")
            return insert(sql, rows)

        with patch.object(self.db, "executemany", side_effect=fail_hourly):
            with self.assertRaisesRegex(RuntimeError, "hourly insert failed"):
                storage.sync_mysql([{**self.row, "available_rooms": 5}], self.db)
        for table in (storage.FORECAST, storage.HOURLY):
            self.assertEqual(self.db.db.execute(f"SELECT available_rooms FROM `{table}`").fetchall(), [("6",)])
