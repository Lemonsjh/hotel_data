import unittest
from contextlib import nullcontext
from datetime import date, datetime
from unittest.mock import patch

from bdx_pms.monthly_storage import COLUMNS, TABLE
from tests.test_bdx_daily_storage import DailyDatabase
from zhuzher_pms import monthly_report as m


class MonthlyTests(unittest.TestCase):
    def setUp(self):
        self.stamp = datetime(2026, 12, 15, 6)
        base = dict(hotel_id="test", hotel_name="测试", snapshot_time=self.stamp, source_platform=m.SOURCE)
        session = patch.object(m, "report_session", return_value=nullcontext((None, base)))
        session.start()
        self.addCleanup(session.stop)
        self.rows = [["项目", "当日", "本月累计", "本年累计", "去年当日", "去年当月", "去年累计"]]
        for label in m.FIELDS:
            self.rows.append([label, "1", "2.5" if label == "房晚数" else "4", "999", "1", "3", "888"])
        report = patch.object(m, "report_rows", return_value=self.rows)
        self.report = report.start()
        self.addCleanup(report.stop)

    def dates(self):
        return [str(call.args[-1]) for call in self.report.call_args_list]

    def test_initial_and_refresh(self):
        rows = m.fetch(self.stamp, False)
        self.assertEqual(len(self.dates()), 12)
        self.assertEqual(self.dates()[-3:], ["2026-10-31", "2026-11-30", "2026-12-14"])
        self.assertCountEqual([r["period_month"] for r in rows],
                              [f"2026-{i:02}" for i in range(1, 13)] + ["2025-10", "2025-11", "2025-12"])
        self.assertEqual(rows[-2]["room_nights"], 2.5)
        self.assertEqual(rows[-1]["room_nights"], 3)
        self.report.reset_mock()
        latest = m.fetch(self.stamp, True)
        self.assertEqual(self.dates(), ["2026-12-14"])
        self.assertEqual([r["period_month"] for r in latest], ["2026-12", "2025-12"])
        db = DailyDatabase(TABLE, dict.fromkeys(COLUMNS))
        self.addCleanup(db.db.close)
        m.sync_mysql(rows, db, source=m.SOURCE)
        m.sync_mysql(latest, db, source=m.SOURCE)
        self.assertEqual(len(db.contents(TABLE)), 15)

    def test_early_year_and_month_close(self):
        self.assertEqual(m.periods(date(2026, 1, 1), False), [(date(2025, 12, 31), date(2024, 12, 31))])
        self.assertEqual(m.periods(date(2026, 2, 1), False), [(date(2026, 1, 31), date(2025, 1, 31))])
        self.assertEqual(m.periods(date(2026, 5, 1), False), [
            (date(2026, 1, 31), None), (date(2026, 2, 28), date(2025, 2, 28)),
            (date(2026, 3, 31), date(2025, 3, 31)), (date(2026, 4, 30), date(2025, 4, 30))])

    def test_leap_year_close(self):
        rows = m.fetch(datetime(2025, 3, 1, 6), True)
        self.assertEqual(self.dates(), ["2025-02-28", "2024-02-29"])
        self.assertEqual(rows[1]["room_nights"], 2.5)

    def test_missing_prior_and_incomplete_response(self):
        for row in self.rows[1:]:
            row[5] = "0"
        self.assertEqual(len(m.fetch(self.stamp, True)), 1)
        self.rows[-1].pop()
        with self.assertRaisesRegex(ValueError, "列不完整"):
            m.fetch(self.stamp, True)
