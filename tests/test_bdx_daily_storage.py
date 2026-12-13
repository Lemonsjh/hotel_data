import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

import pymysql

from bdx_pms import daily_storage as storage
from tests.test_meituan_pms_retention import Database


class DailyDatabase(Database):
    def execute(self, sql, params):
        sql = sql.replace("LEFT(hotel_name, 100)=LEFT(%s, 100)", "SUBSTR(hotel_name, 1, 100)=SUBSTR(%s, 1, 100)")
        return super().execute(sql, params)

    def fetchall(self):
        return [(hotel_id, datetime.fromisoformat(stamp)) for hotel_id, stamp in super().fetchall()]

    def fetchone(self):
        return self.result.fetchone()


class DailyStorageTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = datetime(2026, 12, 2, 18)
        self.yesterday = self.snapshot.date() - timedelta(days=1)
        self.db = DailyDatabase(storage.TABLE, self.row(self.yesterday))
        self.addCleanup(self.db.db.close)

    def row(self, day, **overrides):
        return {
            **dict.fromkeys(storage.COLUMNS), "hotel_id": "hotel", "hotel_name": "测试酒店",
            "source_platform": storage.SOURCE, "business_date": day,
            "dimension_type": storage.DIMENSION, "dimension_name": storage.DIMENSION,
            "room_count": 10, "room_nights": 3.5, "room_revenue": 210, "snapshot_time": self.snapshot,
            **overrides,
        }

    def seed(self, day, **overrides):
        self.db.seed(storage.TABLE, self.row(day, **overrides))

    def test_first_window_and_subsequent_refresh(self):
        today = date(2026, 1, 1)
        initial = storage.collection_dates(today, False)
        self.assertEqual(initial, [date(2025, 12, day) for day in range(2, 32)])
        self.assertEqual(storage.collection_dates(today, True), [date(2025, 12, 31)])
        self.seed(self.yesterday, source_platform="PMS（美团）")
        self.seed(self.yesterday, dimension_type="客源", dimension_name="散客")
        self.assertFalse(storage.has_history(self.db, "hotel"))
        with patch.object(self.db, "execute", side_effect=pymysql.ProgrammingError(1146, "missing table")):
            self.assertFalse(storage.has_history(self.db, "hotel"))

        initial = storage.collection_dates(self.snapshot.date(), False)
        with self.assertRaisesRegex(ValueError, "日期"):
            storage.sync_mysql([self.row(day) for day in initial[1:]], self.db)
        storage.sync_mysql([self.row(day) for day in initial], self.db)
        self.assertTrue(storage.has_history(self.db, "hotel"))
        self.assertEqual(len(self.db.contents(storage.TABLE)), 32)

    def test_replace_only_target_source_dimension_and_dates(self):
        cutoff = self.snapshot.date() - timedelta(days=399)
        expired = cutoff - timedelta(days=1)
        prior = self.yesterday - timedelta(days=1)
        self.seed(self.yesterday, room_revenue=1)
        self.seed(prior, room_revenue=2)
        self.seed(cutoff, room_revenue=3)
        self.seed(expired, room_revenue=4)
        self.seed(expired, source_platform="PMS（美团）", room_revenue=5)
        self.seed(expired, dimension_type="客源", dimension_name="散客", room_revenue=6)
        self.seed(expired, hotel_id="other", hotel_name="其他酒店", room_revenue=7)

        storage.sync_mysql([self.row(self.yesterday)], self.db)
        amounts = self.db.db.execute(f"SELECT room_revenue FROM `{storage.TABLE}`").fetchall()
        self.assertCountEqual(amounts, [(str(revenue),) for revenue in (2, 3, 5, 6, 7, 210)])

    def test_shared_writer_keeps_each_source_separate(self):
        source = "PMS（选住）"
        self.seed(self.yesterday)
        self.assertFalse(storage.has_history(self.db, "hotel", source=source))
        storage.sync_mysql([self.row(self.yesterday, source_platform=source)], self.db, source=source)
        self.assertTrue(storage.has_history(self.db, "hotel", source=source))
        self.assertEqual(len(self.db.contents(storage.TABLE)), 2)

    def test_prefix_collision_stale_batch_and_insert_failure_preserve_rows(self):
        name = "酒" * 100
        newer = self.snapshot + timedelta(minutes=1)
        self.seed(self.yesterday, hotel_id="other", hotel_name=name + "A")
        self.seed(self.yesterday, hotel_name="旧名称", snapshot_time=newer)
        before = self.db.contents(storage.TABLE)
        with self.assertRaisesRegex(ValueError, "其他酒店"):
            storage.sync_mysql([self.row(self.yesterday, hotel_name=name + "B", snapshot_time=newer)], self.db)
        with self.assertRaisesRegex(ValueError, "已有更新"):
            storage.sync_mysql([self.row(self.yesterday)], self.db)
        with patch.object(self.db, "executemany", side_effect=RuntimeError("insert failed")):
            with self.assertRaisesRegex(RuntimeError, "insert failed"):
                storage.sync_mysql([self.row(self.yesterday, snapshot_time=newer)], self.db)
        self.assertEqual(self.db.contents(storage.TABLE), before)
