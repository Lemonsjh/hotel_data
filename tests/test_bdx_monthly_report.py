import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from bdx_pms import monthly_report as report


SNAPSHOT = datetime(2026, 12, 2, 16)
METRICS = {"room_count": 49, "room_nights": Decimal("36.50"), "room_revenue": Decimal("2836.24")}


class MonthlyReportTests(unittest.TestCase):
    def test_first_cutoffs_and_subsequent_month_alignment(self):
        self.assertEqual(report.collection_cutoffs(SNAPSHOT.date(), False), [
            date(2025, 10, 31), date(2025, 11, 30), date(2025, 12, 1),
            date(2026, 10, 31), date(2026, 11, 30), date(2026, 12, 1),
        ])
        self.assertEqual(report.collection_cutoffs(SNAPSHOT.date(), True), [date(2025, 12, 1), date(2026, 12, 1)])
        self.assertEqual(report.collection_cutoffs(date(2027, 1, 1), True), [date(2025, 12, 31), date(2026, 12, 31)])
        self.assertEqual(report.collection_cutoffs(date(2024, 3, 1), True), [date(2023, 2, 28), date(2024, 2, 29)])

    def test_fetches_archived_months_and_aligned_partial_months(self):
        with (patch.object(report, "authenticate", return_value="示例酒店"),
              patch.object(report, "business_day", return_value=SNAPSHOT.date()),
              patch.object(report, "fetch_business_month", return_value=METRICS) as complete,
              patch.object(report, "fetch_manager_month", return_value=METRICS) as partial):
            rows = report.collect("demo", "19", "operator", "secret", "示例酒店", initialized=False,
                                  snapshot=SNAPSHOT, clock=lambda: SNAPSHOT)
        self.assertEqual([call.args[1:3] for call in complete.call_args_list], [(2025, 10), (2025, 11), (2026, 10), (2026, 11)])
        self.assertEqual([call.args[1] for call in partial.call_args_list], [date(2025, 12, 1), date(2026, 12, 1)])
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[-1]["room_nights"], Decimal("36.50"))
        self.assertEqual(rows[-1]["occupancy_rate"], Decimal("74.49"))
        self.assertEqual(rows[-1]["adr"], Decimal("77.71"))
        self.assertEqual(rows[-1]["revpar"], Decimal("57.88"))

    def test_empty_comparison_is_omitted_and_empty_target_fails(self):
        with (patch.object(report, "authenticate", return_value="示例酒店"),
              patch.object(report, "business_day", return_value=SNAPSHOT.date()),
              patch.object(report, "fetch_manager_month", side_effect=[None, METRICS, METRICS, None])):
            kwargs = {"initialized": True, "snapshot": SNAPSHOT, "clock": lambda: SNAPSHOT}
            rows = report.collect("demo", "19", "operator", "secret", "示例酒店", **kwargs)
            self.assertEqual([row["period_month"] for row in rows], ["2026-12"])
            with self.assertRaisesRegex(ValueError, "未返回目标月份"):
                report.collect("demo", "19", "operator", "secret", "示例酒店", **kwargs)
