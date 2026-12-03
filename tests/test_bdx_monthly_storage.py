import os
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql

from bdx_pms import monthly_storage as storage
from tests.test_bdx_daily_storage import DailyDatabase


class MonthlyStorageTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = datetime(2026, 12, 2, 18)
        self.db = DailyDatabase(storage.TABLE, self.row("2026-12"))
        self.addCleanup(self.db.db.close)
        retention = patch.dict(os.environ, {"PMS_RETENTION": "{}"})
        retention.start()
        self.addCleanup(retention.stop)

    def row(self, month, **overrides):
        return {
            "hotel_id": "hotel", "hotel_name": "测试酒店", "source_platform": storage.SOURCE,
            "period_month": month, "dimension_type": storage.DIMENSION, "dimension_name": storage.DIMENSION,
            "room_type_id": None, "maintain_rooms": None, "room_count": 20, "room_nights": 3.5,
            "room_revenue": 210, "occupancy_rate": 17.5, "adr": 60, "revpar": 10.5,
            "snapshot_time": self.snapshot, **overrides,
        }

    def seed(self, month, **overrides):
        self.db.seed(storage.TABLE, self.row(month, **overrides))

    def test_history_ignores_other_hotels_sources_and_dimensions(self):
        self.seed("2026-12", hotel_id="other", hotel_name="其他酒店")
        self.seed("2026-12", source_platform="PMS（美团）")
        self.seed("2026-12", dimension_type="客源", dimension_name="散客")
        self.assertFalse(storage.has_history(self.db, "hotel"))
        with patch.object(self.db, "execute", side_effect=pymysql.ProgrammingError(1146, "missing table")):
            self.assertFalse(storage.has_history(self.db, "hotel"))
        storage.sync_mysql([self.row("2026-12")], self.db)
        self.assertTrue(storage.has_history(self.db, "hotel"))

    def test_replace_returned_months_only_and_apply_retention(self):
        self.seed("2026-12", room_revenue=1)
        self.seed("2026-12", source_platform="PMS（美团）", room_revenue=2)
        self.seed("2026-12", dimension_type="客源", dimension_name="散客", room_revenue=3)
        self.seed("2026-09", snapshot_time=self.snapshot + timedelta(minutes=1), room_revenue=4)
        self.seed("2024-01", room_revenue=5)
        self.seed("2023-12", room_revenue=6)
        self.seed("2023-12", hotel_id="other", hotel_name="其他酒店", room_revenue=7)
        self.seed("2023-12", source_platform="PMS（美团）", room_revenue=8)
        rows = [self.row("2026-12"), self.row("2025-12")]
        del rows[0]["maintain_rooms"]
        storage.sync_mysql(rows, self.db)
        amounts = self.db.db.execute(f"SELECT period_month,room_revenue FROM `{storage.TABLE}`").fetchall()
        self.assertCountEqual(amounts, [("2026-12", "210"), ("2025-12", "210"), ("2026-12", "2"),
                                         ("2026-12", "3"), ("2026-09", "4"), ("2024-01", "5"),
                                         ("2023-12", "7"), ("2023-12", "8")])

    def test_preserve_saved_month_when_conflict_or_insert_fails(self):
        name = "酒" * 100
        newer = self.snapshot + timedelta(minutes=1)
        self.seed("2026-12", hotel_id="other", hotel_name=name + "A")
        self.seed("2026-12", hotel_name="旧名称", snapshot_time=newer)
        before = self.db.contents(storage.TABLE)
        with self.assertRaisesRegex(ValueError, "其他酒店"):
            storage.sync_mysql([self.row("2026-12", hotel_name=name + "B", snapshot_time=newer)], self.db)
        with self.assertRaisesRegex(ValueError, "已有更新"):
            storage.sync_mysql([self.row("2026-12")], self.db)
        with patch.object(self.db, "executemany", side_effect=RuntimeError("insert failed")):
            with self.assertRaisesRegex(RuntimeError, "insert failed"):
                storage.sync_mysql([self.row("2026-12", snapshot_time=newer)], self.db)
        self.assertEqual(self.db.contents(storage.TABLE), before)

    def test_reject_invalid_month_and_missing_required_metric(self):
        for rows in ([self.row("2026-2")], [self.row("2026-12", snapshot_time=datetime(2026, 12, 1, 18))],
                     [self.row("2026-12"), self.row("2026-12")], [self.row("2026-12", adr=None)]):
            with self.subTest(rows=rows):
                with self.assertRaises(ValueError):
                    storage.sync_mysql(rows, self.db)
        self.assertEqual(self.db.contents(storage.TABLE), [])
