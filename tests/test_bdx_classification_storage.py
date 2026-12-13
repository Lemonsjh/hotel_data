import unittest
from datetime import date, datetime, timedelta

from bdx_pms import classification_storage as storage
from tests.test_meituan_pms_retention import Database


class ClassificationDatabase(Database):
    KEYS = {**Database.KEYS, storage.TABLE: "hotel_id,snapshot_date,section,room_type_name,dimension_code"}

    def fetchall(self):
        if self.query.startswith("SELECT source_platform, snapshot_date"):
            return [(source, date.fromisoformat(day), datetime.fromisoformat(stamp), *key)
                    for source, day, stamp, *key in self.result.fetchall()]
        return super().fetchall()


class ClassificationStorageTests(unittest.TestCase):
    def row(self, stamp, source=storage.SOURCE):
        row = dict.fromkeys(storage.COLUMNS)
        start, end = storage.report_window(stamp.date())
        row.update(hotel_id="demo", hotel_name="示例酒店", source_platform=source, snapshot_date=stamp.date(),
                   period_start=start, period_end=end, section="summary", room_type_name="示例房型",
                   dimension_code="", dimension_name="", room_count=90, snapshot_time=stamp)
        return row

    def test_replaces_own_snapshot_and_rejects_current_key_owned_by_another_pms(self):
        today = datetime(2026, 12, 2, 16)
        yesterday = today - timedelta(days=1)
        current = self.row(today)
        db = ClassificationDatabase(storage.TABLE, current)
        self.addCleanup(db.db.close)
        db.seed(storage.TABLE, self.row(yesterday))
        db.seed(storage.TABLE, self.row(today, source="PMS（美团）"))
        with self.assertRaisesRegex(ValueError, "其他 PMS"):
            storage.sync_mysql([current], db)
        self.assertEqual(len(db.contents(storage.TABLE)), 2)
        db.db.execute(f"DELETE FROM {storage.TABLE} WHERE source_platform=?", ("PMS（美团）",))
        db.seed(storage.TABLE, self.row(yesterday, source="PMS（美团）") | {"room_type_name": "其他房型"})
        storage.sync_mysql([current], db)
        self.assertCountEqual(db.db.execute(f"SELECT source_platform,snapshot_date FROM {storage.TABLE}").fetchall(),
                              [(storage.SOURCE, str(today.date())), ("PMS（美团）", str(yesterday.date()))])

    def test_writer_with_xuanzhu_uses_its_own_alias_and_replaces_its_snapshot(self):
        today = datetime(2026, 12, 2, 16)
        source = "PMS（选住）"
        current = self.row(today, source=source)
        db = ClassificationDatabase(storage.TABLE, current)
        self.addCleanup(db.db.close)
        db.seed(storage.TABLE, self.row(today - timedelta(days=1), source=source))
        db.db.executemany("INSERT INTO hotel_room_type_mapping VALUES (?, ?, 1, '', ?, ?)",
                          [("demo", "pms_bdx", "示例房型", "bdx"), ("demo", "pms_xuanzhu", "示例房型", "选住ID")])
        db.commit()
        storage.sync_mysql([current], db, source=source, mapping_platform="pms_xuanzhu")
        self.assertEqual(db.db.execute(f"SELECT source_platform,room_type_id FROM {storage.TABLE}").fetchall(),
                         [(source, "选住ID")])
