import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import Mock, patch

from bdx_pms import daily_report as report
from bdx_pms import settled_rent

SNAPSHOT = datetime(2026, 12, 2, 10)


class DailyReportTests(unittest.TestCase):
    def test_uses_only_room_rent_for_financial_reconciliation(self):
        items = [
            {"zwdm": "F001", "dr": "2836.2400"},
            {"zwdm": "x001", "dr": "3100.42"},
            {"zwdm": "S001", "dr": "2774.04"},
        ]
        day = date(2026, 12, 1)
        with patch.object(settled_rent, "request_json", return_value={"data": items}) as request:
            report.check_room_revenue(Mock(), day, Decimal("2836.24"), report="JY01", source="经理日报")
            self.assertEqual(request.call_args.kwargs["json"]["queryDate"], "2026-12-01")
            with self.assertRaisesRegex(ValueError, "房租小计 .*不一致"):
                report.check_room_revenue(Mock(), day, Decimal("3100.42"), report="JY01", source="经理日报")

    def test_first_run_queries_30_complete_days_and_daily_runs_only_yesterday(self):
        metrics = {"room_revenue": Decimal("123.45"), "room_nights": Decimal("2.50")}
        with (patch.object(report, "authenticate", return_value="示例酒店"),
              patch.object(report, "business_day", return_value=SNAPSHOT.date()),
              patch.object(report, "fetch_manager_daily", return_value=metrics) as manager,
              patch.object(report, "check_room_revenue") as check):
            for initialized, count in ((False, 30), (True, 1)):
                manager.reset_mock()
                check.reset_mock()
                rows = report.collect("demo", "0019", "operator", "secret", "示例酒店", initialized=initialized,
                                      snapshot=SNAPSHOT, clock=lambda: SNAPSHOT)
                self.assertEqual(len(rows), count)
                self.assertEqual(rows[0]["business_date"], date(2026, 12, 1) if initialized else date(2026, 11, 2))
                self.assertEqual(rows[-1]["business_date"], date(2026, 12, 1))
                self.assertEqual(rows[-1]["room_nights"], Decimal("2.50"))
                self.assertEqual(manager.call_count, count)
                self.assertEqual(check.call_count, count)
