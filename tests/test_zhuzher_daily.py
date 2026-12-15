import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock

from tests.test_bdx_daily_storage import DailyDatabase
from zhuzher_pms import daily_report as d


def item(name, value):
    return [name, str(value)] + ["0"] * 5


class DailyTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 12, 14)
        self.base = dict(hotel_id="test", hotel_name="示例酒店", source_platform=d.SOURCE,
                         snapshot_time=datetime(2026, 12, 15, 6))
        self.primary = [item("客房总数", 40), item("总实际收入", 500), item("可出租房数", 33)]
        for label, a, b, total in [
            ("房费收入分析", 180, 202.84, 382.84), ("房晚数分析", 2, 3, 5),
            ("平均房价分析", 90, 67.61, 76.57), ("出租率分析", 5, 7.5, 12.5)
        ]:
            self.primary.append([label])
            if label in ("房费收入分析", "平均房价分析"):
                self.primary.append(item("哑房", 0))
            channels = [item("门店", a), item("携程", b)]
            self.primary.extend(channels[::-1] if label == "房晚数分析" else channels)
            self.primary.append(item("小计：", total))
        self.other = [item("客房总数", 40), item("房租收入", 382.84), item("房晚数", 5),
                      item("空房数(不含维修、停用房)", 32), item("RevPAR", 9.57), item("综合RevPAR", 15)]

    def rows(self):
        return list(d.daily_rows(self.primary, self.other, self.day, self.base))

    def test_only_recent_days_without_prior_year(self):
        today = self.day + timedelta(days=1)
        self.assertEqual(d.collection_dates(today, False), [today - timedelta(days=i) for i in range(30, 0, -1)])
        self.assertEqual(d.collection_dates(today, True), [self.day])

    def test_sections_join_by_name(self):
        rows = {r["dimension_name"]: r for r in self.rows()}
        self.assertEqual(rows[d.DIMENSION]["remaining_rooms"], 32)
        self.assertEqual(rows[d.DIMENSION]["revpar"], Decimal("9.57"))
        self.assertEqual(rows["携程"]["room_nights"], 3)
        self.assertEqual(rows["携程"]["room_revenue"], Decimal("202.84"))
        self.assertIsNone(rows["哑房"].get("room_nights"))

    def test_mismatch(self):
        self.other[1] = item("房租收入", 400)
        with self.assertRaisesRegex(ValueError, "不一致"):
            self.rows()
        self.primary.remove(item("门店", 180))
        with self.assertRaisesRegex(ValueError, "不完整"):
            self.rows()

    def test_reject_wrong_day(self):
        session = Mock()
        session.post.return_value.status_code = 200
        session.post.return_value.content = "".join(f"<tr><td>{v}</td></tr>" for v in
            ("示例酒店", "经理日报表", "营业日期：2026-12-13")).encode()
        with self.assertRaisesRegex(ValueError, "营业日"):
            d.read_table(session, 337, self.day, "示例酒店")

    def test_replace_and_reject_older_snapshot(self):
        db = DailyDatabase(d.TABLE, dict.fromkeys(d.COLUMNS))
        self.addCleanup(db.db.close)
        rows = self.rows()
        d.sync_mysql(rows, [self.day], db)
        d.sync_mysql(rows, [self.day], db)
        self.assertEqual(len(db.contents(d.TABLE)), 4)
        for row in rows:
            row["snapshot_time"] -= timedelta(minutes=5)
        with self.assertRaisesRegex(ValueError, "更新批次"):
            d.sync_mysql(rows, [self.day], db)
        self.assertEqual(len(db.contents(d.TABLE)), 4)
