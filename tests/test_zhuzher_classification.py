import unittest
from contextlib import nullcontext
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from bdx_pms.classification_storage import COLUMNS, TABLE
from tests.test_bdx_classification_storage import ClassificationDatabase
from zhuzher_pms import classification_report as jl


def item(name, rooms="0", nights="0", rent="0"):
    return [name, rooms, "0", "0", "0", "0", "0", nights, "0", "0", "0", rent, rent, "0", "0"]


class ClassificationTests(unittest.TestCase):
    def setUp(self):
        self.stamp = datetime(2026, 12, 15, 6)
        self.base = dict(hotel_id="demo", hotel_name="示例", source_platform=jl.SOURCE, snapshot_time=self.stamp)
        sold = item("大床", "90", "4.5", "450")
        sold[8], sold[13] = "5.00", "100"
        self.table = [jl.HEADER, sold, item("双床", "30"), item("哑房"),
                      ["总计", "120", "0", "0", "0", "0", "0", "4.5", "3.75", "5", "450", "500"]]

    def test_snapshot_and_mapping(self):
        with patch.object(jl, "report_session", return_value=nullcontext((None, self.base))), \
                patch.object(jl, "report_rows", return_value=self.table) as report:
            rows = jl.fetch(self.stamp)
        report.assert_called_once_with(None, "flsyfxb", "客房类别收益分析报表",
                                       {"id": 317, "para.sdate": "2026-11-15", "para.edate": "2026-12-14"},
                                       "示例", "2026-11-15 至 2026-12-14")
        self.assertEqual([r["room_type_name"] for r in rows], ["大床", "双床"])
        self.assertEqual(rows[0]["revpar"], Decimal("5.0000"))
        self.assertIsNone(rows[0]["overnight_room_count"])
        db = ClassificationDatabase(TABLE, dict.fromkeys(COLUMNS))
        self.addCleanup(db.db.close)
        db.db.execute("INSERT INTO hotel_room_type_mapping VALUES ('demo','pms_zhuzher',1,'','大床','A')")
        db.commit()
        for _ in range(2):
            jl.sync_mysql(rows, db, source=jl.SOURCE, mapping_platform="pms_zhuzher")
        self.assertCountEqual(db.db.execute(f"SELECT room_type_name,room_type_id FROM {TABLE}").fetchall(),
                              [("大床", "A"), ("双床", None)])

    def test_partial_or_inconsistent(self):
        with self.assertRaisesRegex(ValueError, "缺少报表总计"):
            jl.transform(self.table[:-1], self.base)
        self.table[-1][10] = "449"
        with self.assertRaisesRegex(ValueError, "总计不符"):
            jl.transform(self.table, self.base)
        self.table[1].pop()
        with self.assertRaisesRegex(ValueError, "指标不完整"):
            jl.transform(self.table, self.base)
