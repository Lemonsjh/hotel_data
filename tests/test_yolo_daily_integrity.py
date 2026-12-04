import io
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from yolo_pms import yolo_daily_report_data as daily
from yolo_pms import yolo_jy03_data as monthly


class YoloReportIntegrityTests(unittest.TestCase):
    config = SimpleNamespace(hotel_id="test", hotel_name="测试酒店")
    snapshot = datetime(2026, 12, 4, 15)
    business_date = date(2026, 12, 3)

    def test_daily_room_type_error_blocks_both_writers(self):
        common = {
            "business_date": self.business_date.isoformat(),
            "dimension_group": daily.ROOM_TYPE_GROUP,
            "total_rooms": "30", "room_revenue": "400", "adr": "100",
        }
        records = [
            {**common, "dimension_value": "大床房", "room_nights": "4"},
            {**common, "dimension_value": "双床房", "room_nights": "invalid"},
        ]
        output = io.StringIO()
        with (
            patch.object(daily, "collection_dates", return_value=[self.business_date]),
            patch.object(daily, "query", return_value=records),
            patch.object(daily, "replace_snapshot") as replace,
            patch.object(daily, "save_output", return_value=Path("daily-summary.json")),
            redirect_stdout(output),
        ):
            result = daily.collect(self.config, self.snapshot)
        replace.assert_not_called()
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["skipped_rows"], 1)
        self.assertIn("WARN 经营报表跳过 1 行", output.getvalue())

    def test_monthly_invalid_latest_day_does_not_replace_with_older_total(self):
        common = {"total_rooms": "30", "day_nights": "4", "day_revenue": "400", "month_nights": "9"}
        records = [
            {**common, "business_date": "2026-12-02", "month_revenue": "800"},
            {**common, "business_date": "2026-12-03", "month_revenue": "invalid"},
        ]
        output = io.StringIO()
        with (
            patch.object(monthly, "collection_months", return_value=[date(2026, 12, 1)]),
            patch.object(monthly, "has_monthly_data", return_value=True),
            patch.object(monthly, "fetch_daily", return_value=records),
            patch.object(monthly, "replace_periods") as replace,
            patch.object(monthly, "save_output", return_value=Path("monthly-summary.json")),
            redirect_stdout(output),
        ):
            result = monthly.collect(self.config, self.snapshot)
        replace.assert_not_called()
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["skipped_rows"], 1)
        self.assertIn("WARN 经营报表跳过 1 行", output.getvalue())

    def test_daily_replaces_only_dates_with_room_type_rows(self):
        previous = date(2026, 12, 2)
        record = {
            "business_date": self.business_date.isoformat(),
            "dimension_group": daily.ROOM_TYPE_GROUP,
            "dimension_value": "大床房", "total_rooms": "30",
            "room_nights": "4", "room_revenue": "400", "adr": "100",
        }
        with (
            patch.object(daily, "collection_dates", return_value=[previous, self.business_date]),
            patch.object(daily, "query", return_value=[record]),
            patch.object(daily, "replace_snapshot", return_value=1) as replace,
            patch.object(daily, "save_output"),
            redirect_stdout(io.StringIO()),
        ):
            result = daily.collect(self.config, self.snapshot)
        self.assertFalse(result["incomplete"])
        self.assertEqual([call.args[4] for call in replace.call_args_list], [(self.business_date,)] * 2)


if __name__ == "__main__":
    unittest.main()
