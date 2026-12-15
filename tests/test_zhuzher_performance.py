import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from bdx_pms.room_performance_storage import TABLE
from tests.test_bdx_room_performance_storage import RoomPerformanceDatabase
from zhuzher_pms import room_performance_report as jl


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        stamp = datetime(2026, 12, 15, 8)
        self.day = stamp.date() - timedelta(days=1)
        self.base = dict(hotel_id="test", hotel_name="测试", source_platform=jl.SOURCE, snapshot_time=stamp)
        self.table = [
            "房型 房间总数 停用房 维修房 可住维修房 自用房 免费房 房晚 出租率% 人晚 每房人数 房租收入 收入合计 平均房价 房均消费".split(),
            ["营业日期", str(self.day)],
            "大床 8 0 0 0 0 0 0.5 6.25 1 1 125 140 250 280".split(),
            "双床 2 0 0 0 0 0 0 0 0 0 0 0 0 0".split(),
            ["哑房"] + ["0"] * 14,
            "总计 10 0 0 0 0 0 0.5 5 1 125 140".split(),
        ]
        self.ids = {"大床": "01", "双床": "02"}
        self.expected = dict(room_count=10, room_revenue=125, room_nights=Decimal("0.5"))

    def rows(self):
        return jl.transform(self.table, self.day, self.base, self.ids, self.expected)

    def test_half_night_zero_and_dummy(self):
        king, twin = self.rows()
        self.assertEqual(king["room_revenue"], 125)
        self.assertEqual(king["revpar"], Decimal("15.6250"))
        self.assertEqual(twin["room_nights"], 0)
        self.assertEqual(twin["pms_rate_room_type_id"], "02")

    def test_reject_mismatch_and_missing_id(self):
        self.expected["room_nights"] = 1
        with self.assertRaisesRegex(ValueError, "JY01"):
            self.rows()
        self.ids.pop("双床")
        with self.assertRaisesRegex(ValueError, "编号"):
            self.rows()

    def test_missing_total_or_wrong_day(self):
        self.table.pop()
        with self.assertRaisesRegex(ValueError, "合计"):
            self.rows()
        self.table[1][1] = str(self.day - timedelta(days=1))
        with self.assertRaisesRegex(ValueError, "营业日"):
            self.rows()

    def test_queries_only_yesterday(self):
        with (patch.object(jl, "report_session") as session,
              patch.object(jl.requests, "get"), patch.object(jl, "room_types", return_value=self.ids),
              patch.object(jl, "report_rows", return_value=self.table) as report,
              patch.object(jl, "read_table") as daily, patch.object(jl, "manager", return_value=(self.expected, {})),
              patch.dict(jl.os.environ, ZHUZHER_COOKIE="test")):
            session.return_value.__enter__.return_value = (None, self.base)
            rows = jl.fetch(self.base["snapshot_time"])
        self.assertEqual({r["business_date"] for r in rows}, {self.day})
        report.assert_called_once()
        self.assertEqual(report.call_args.args[3], {"id": 331, "para.sdate": str(self.day), "para.edate": str(self.day)})
        daily.assert_called_once_with(None, 337, self.day, self.base["hotel_name"])

    def test_rollback_and_alias(self):
        rows = self.rows()
        db = RoomPerformanceDatabase(TABLE, rows[0])
        self.addCleanup(db.db.close)
        db.db.execute("INSERT INTO hotel_room_type_mapping VALUES ('test','pms_zhuzher',1,'','双床','A')")
        def write():
            jl.sync_mysql(rows, db, source=jl.SOURCE, mapping_platform="pms_zhuzher")
        write()
        before = db.contents(TABLE)
        self.assertEqual(sum(r[-1] == "A" for r in before), 1)
        with patch.object(db, "executemany", side_effect=RuntimeError("写入失败")):
            with self.assertRaises(RuntimeError):
                write()
        self.assertEqual(db.contents(TABLE), before)

    def test_before_five_skips(self):
        with patch.object(jl, "datetime") as clock, patch.object(jl, "fetch") as fetch, patch("sys.argv", ["jl01"]):
            clock.now.return_value = datetime(2026, 12, 15, 4, 59)
            jl.main()
            fetch.assert_not_called()
