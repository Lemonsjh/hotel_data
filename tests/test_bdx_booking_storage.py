import os
import sqlite3
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from bdx_pms import booking_storage as storage
from tests.test_meituan_pms_retention import Database


class BookingDatabase(Database):
    KEYS = {**Database.KEYS, storage.TABLE: "id"}

    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        fields = ", ".join(f"`{column}` TEXT" for column in storage.COLUMNS)
        self.db.execute(f"CREATE TABLE `{storage.TABLE}` (id INTEGER PRIMARY KEY, {fields})")
        self.db.execute("CREATE TABLE hotel_room_type_mapping (hotel_id TEXT, source_platform TEXT, is_active INT, "
                        "source_product_id TEXT, source_room_type_name TEXT, room_type_id TEXT)")

    def fetchone(self):
        return self.result.fetchone()


class BookingStorageTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = datetime(2026, 12, 2, 18, 30)
        self.today = self.snapshot.date()
        self.windows = storage.booking_windows(self.today, False)
        self.db = BookingDatabase()
        self.addCleanup(self.db.db.close)

    def row(self, order_id, offset, **overrides):
        return {
            "hotel_id": "test", "hotel_name": "测试酒店", "source_platform": storage.SOURCE,
            "order_id": order_id, "arrival_time": self.snapshot + timedelta(days=offset),
            "snapshot_time": self.snapshot, "room_type_name": "King", "room_price": 200,
            **overrides,
        }

    def test_first_and_incremental_windows_and_marker_scope(self):
        self.assertEqual(storage.booking_windows(self.today, True),
                         [(date(2026, 11, 3), self.today), (date(2026, 12, 3), date(2027, 1, 1))])
        self.assertEqual(self.windows, [(self.today, date(2027, 1, 1))])
        with patch.dict(os.environ, {"HOTEL_OTA_MYSQL_DATABASE": "db1"}):
            one = storage.initial_marker("test", "001")
            self.assertNotEqual(one, storage.initial_marker("test", "002"))
            self.assertNotEqual(one, storage.initial_marker("other", "001"))
        with patch.dict(os.environ, {"HOTEL_OTA_MYSQL_DATABASE": "db2"}):
            self.assertNotEqual(one, storage.initial_marker("test", "001"))

    def test_scoped_replacement_exact_alias_and_90_day_boundary(self):
        for row in (
            self.row("expired", -90), self.row("boundary", -89), self.row("outside", 31),
            self.row("stale", 30), self.row("other-hotel", 0, hotel_id="other"),
            self.row("other-source", 0, source_platform="PMS（美团）"),
        ):
            self.db.seed(storage.TABLE, row)
        self.db.db.executemany("INSERT INTO hotel_room_type_mapping VALUES (?, ?, 1, '', ?, ?)",
                               [("test", "pms_bdx", "King", "exact"), ("test", "pms_bdx", "KING", "wrong-case"),
                                ("test", "pms_meituan", "King", "wrong-source")])
        self.db.commit()
        incoming = [self.row("new", 0), self.row("new", 0, room_price=150)]
        storage.sync_mysql(incoming, "test", self.windows, self.snapshot, self.db)
        stored = self.db.db.execute(f"SELECT order_id, room_type_id, room_price FROM `{storage.TABLE}`").fetchall()
        self.assertCountEqual(stored, [
            ("boundary", None, "200"), ("outside", None, "200"),
            ("other-hotel", None, "200"), ("other-source", None, "200"),
            ("new", "exact", "200"), ("new", "exact", "150"),
        ])

        storage.sync_mysql([], "test", self.windows, self.snapshot, self.db)
        ids = self.db.db.execute(f"SELECT order_id FROM `{storage.TABLE}`").fetchall()
        self.assertCountEqual(ids, [("boundary",), ("outside",), ("other-hotel",), ("other-source",)])

    def test_newer_or_failed_batch_retains_existing_rows(self):
        self.db.seed(storage.TABLE, self.row("existing", 0, snapshot_time=self.snapshot + timedelta(minutes=1)))
        with self.assertRaisesRegex(ValueError, "已有更新"):
            storage.sync_mysql([], "test", self.windows, self.snapshot, self.db)

        snapshot = self.snapshot + timedelta(minutes=2)
        row = self.row("new", 0, snapshot_time=snapshot)
        with patch.object(self.db, "executemany", side_effect=RuntimeError("insert failed")):
            with self.assertRaisesRegex(RuntimeError, "insert failed"):
                storage.sync_mysql([row], "test", self.windows, snapshot, self.db)
        self.assertEqual(self.db.db.execute(f"SELECT order_id FROM `{storage.TABLE}`").fetchall(), [("existing",)])
