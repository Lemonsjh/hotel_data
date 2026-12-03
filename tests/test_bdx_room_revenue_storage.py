import os
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pymysql

from bdx_pms import room_revenue_storage as storage
from tests.test_meituan_pms_retention import Database


class RevenueDatabase(Database):
    KEYS = {**Database.KEYS, storage.TABLE: "hotel_id," + ",".join(storage.ROW_KEY)}

    def fetchone(self):
        return self.result.fetchone()


class RoomRevenueStorageTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = datetime(2026, 12, 2, 18)
        self.yesterday = self.snapshot.date() - timedelta(days=1)
        self.db = RevenueDatabase(storage.TABLE, self.row(self.yesterday))
        self.addCleanup(self.db.db.close)
        retention = patch.dict(os.environ, {"PMS_RETENTION": "{}"})
        retention.start()
        self.addCleanup(retention.stop)

    def row(self, day, **overrides):
        return {
            **dict.fromkeys(storage.COLUMNS), "hotel_id": "hotel", "hotel_name": "测试酒店",
            "source_platform": storage.SOURCE, "business_date": day, "charge_subject": "房租",
            "order_id": "order", "source_payment_id": "", "room_no": "101", "room_type_name": "King",
            "room_fee": Decimal("87.80"), "room_nights": Decimal("0.5"),
            "snapshot_time": self.snapshot, **overrides,
        }

    def seed(self, day, **overrides):
        self.db.seed(storage.TABLE, self.row(day, **overrides))

    def test_initial_window_clears_confirmed_empty_days_and_applies_retention(self):
        first = self.yesterday - timedelta(days=29)
        previous = first - timedelta(days=1)
        cutoff = self.snapshot.date() - timedelta(days=399)
        expired = cutoff - timedelta(days=1)
        for day in (first, previous, self.yesterday, cutoff, expired):
            self.seed(day)
        self.seed(expired, hotel_id="other", hotel_name="其他酒店")
        self.seed(expired, source_platform="PMS（美团）", order_id="other-source")
        self.seed(self.snapshot.date())
        rows = [self.row(self.yesterday, room_fee=80)]
        storage.sync_mysql(rows, "hotel", self.snapshot, initialized=False, connection=self.db)
        saved = self.db.db.execute(f"SELECT hotel_id,source_platform,business_date,room_fee FROM `{storage.TABLE}`").fetchall()
        self.assertCountEqual(saved, [
            ("hotel", storage.SOURCE, str(self.yesterday), "80"),
            ("hotel", storage.SOURCE, str(previous), "87.80"),
            ("hotel", storage.SOURCE, str(cutoff), "87.80"),
            ("hotel", storage.SOURCE, str(self.snapshot.date()), "87.80"),
            ("other", storage.SOURCE, str(expired), "87.80"),
            ("hotel", "PMS（美团）", str(expired), "87.80"),
        ])

    def test_incremental_exact_room_mapping_and_optional_fields(self):
        previous = self.yesterday - timedelta(days=1)
        self.seed(previous)
        self.seed(self.yesterday, order_id="old")
        self.db.db.executemany(
            "INSERT INTO hotel_room_type_mapping VALUES (?, ?, 1, '', ?, ?)",
            [("hotel", "pms_bdx", "King", "exact"), ("hotel", "pms_bdx", "KING", "wrong-case"),
             ("hotel", "pms_meituan", "King", "wrong-source"), ("hotel", "pms_bdx", "Ambiguous", "a"),
             ("hotel", "pms_bdx", "Ambiguous", "b")],
        )
        self.db.commit()
        rows = [self.row(self.yesterday, order_id=None, source_payment_id=None, room_fee=Decimal("-12.30"), room_nights=0),
                self.row(self.yesterday, order_id="new", room_no="102", room_type_name="Ambiguous")]
        storage.sync_mysql(rows, "hotel", self.snapshot, initialized=True, connection=self.db)
        saved = self.db.db.execute(f"SELECT business_date,order_id,source_payment_id,room_type_id,room_fee,room_nights,"
                                   f"checkout_time,channel_unit_id FROM `{storage.TABLE}`").fetchall()
        self.assertCountEqual(saved, [
            (str(previous), "order", "", None, "87.80", "0.5", None, None),
            (str(self.yesterday), "", "", "exact", "-12.30", "0", None, None),
            (str(self.yesterday), "new", "", None, "87.80", "0.5", None, None),
        ])

    def test_history_and_empty_window_with_cross_source_stale_and_rollback(self):
        previous = self.yesterday - timedelta(days=1)
        self.seed(previous, hotel_id="other")
        self.seed(self.yesterday, source_platform="PMS（美团）")
        self.assertFalse(storage.has_history(self.db, "hotel"))
        with patch.object(self.db, "execute", side_effect=pymysql.ProgrammingError(1146, "missing table")):
            self.assertFalse(storage.has_history(self.db, "hotel"))
        with self.assertRaisesRegex(ValueError, "其他 PMS"):
            storage.sync_mysql([], "hotel", self.snapshot, initialized=True, connection=self.db)

        newer = self.snapshot + timedelta(minutes=1)
        self.db.db.execute(f"UPDATE `{storage.TABLE}` SET source_platform=?, snapshot_time=? WHERE hotel_id=?",
                           (storage.SOURCE, newer.isoformat(sep=" "), "hotel"))
        self.db.commit()
        self.assertTrue(storage.has_history(self.db, "hotel"))
        before = self.db.contents(storage.TABLE)
        with self.assertRaisesRegex(ValueError, "更新批次"):
            storage.sync_mysql([], "hotel", self.snapshot, initialized=True, connection=self.db)
        with patch.object(self.db, "executemany", side_effect=RuntimeError("insert failed")):
            with self.assertRaisesRegex(RuntimeError, "insert failed"):
                storage.sync_mysql([self.row(self.yesterday, snapshot_time=newer)], "hotel", newer,
                                   initialized=True, connection=self.db)
        self.assertEqual(self.db.contents(storage.TABLE), before)
        storage.sync_mysql([], "hotel", newer, initialized=True, connection=self.db)
        self.assertFalse(storage.has_history(self.db, "hotel"))
        self.assertTrue(storage.has_history(self.db, "other"))

    def test_reject_duplicate_or_out_of_window_row(self):
        for rows in ([self.row(self.yesterday), self.row(self.yesterday)],
                     [self.row(self.yesterday - timedelta(days=1))]):
            with self.subTest(rows=rows):
                with self.assertRaisesRegex(ValueError, "唯一键|日期"):
                    storage.sync_mysql(rows, "hotel", self.snapshot, initialized=True, connection=self.db)
