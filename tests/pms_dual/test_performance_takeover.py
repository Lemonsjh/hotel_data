"""双 PMS 的 JL02 在接管日起计算要写入的目标日期。"""
from datetime import date, datetime, timedelta
from decimal import Decimal
import unittest
from unittest.mock import MagicMock, patch

from meituan_pms.performance_report import CATEGORY, CORE_METRICS, collection_dates
from meituan_pms.takeover import ENV_KEY
from pms_dual import jobs, store
from pms_dual.business import SOURCE, merge_jl02


STAMP = datetime(2026, 12, 9, 12)
CUTOFF = date(2026, 11, 5)
LAST_DAY = date(2026, 12, 8)
TARGETS = {date(2026, 11, 30), LAST_DAY}
YEAR_START = date(2026, 1, 1)


def metrics(dates, source=SOURCE):
    return [{"hotel_id": "h1", "hotel_name": "测试酒店", "source_platform": source,
             "business_date": day, "category": CATEGORY, "metric_name": metric,
             "value_day": Decimal(1), "value_month": Decimal(1), "value_year": Decimal(1),
             "snapshot_time": STAMP} for day in sorted(dates) for metric in sorted(CORE_METRICS)]


class PerformanceTakeoverTests(unittest.TestCase):
    def test_job_uses_only_eligible_dates_and_keeps_year_to_date_history(self):
        days = {YEAR_START + timedelta(days=offset): {"nights": 1, "revenue": 10, "rentable": 2, "room_count": 2}
                for offset in range((LAST_DAY - YEAR_START).days + 1)}
        months = {f"2026-{month:02d}": {"room_count": 2, "maintain_rooms": 0, "nights": 1, "revenue": 10}
                  for month in range(1, 13)}
        with (patch.dict("os.environ", {ENV_KEY: CUTOFF.isoformat()}),
              patch.object(jobs, "hotel_context", return_value=("h1", "测试酒店")),
              patch.object(jobs, "_ids", return_value=("cookie", "h1", "1")),
              patch.object(jobs, "collect_performance", return_value=metrics(TARGETS, store.PREVIOUS_MEITUAN)),
              patch.object(jobs, "fetch_months", return_value=months) as fetch_months,
              patch.object(jobs, "fetch_daily", return_value=days) as fetch_daily,
              patch.object(jobs, "remember")):
            rows = jobs.run_performance(lambda: STAMP)

        fetch_months.assert_called_once_with(YEAR_START, STAMP.date())
        fetch_daily.assert_called_once_with(YEAR_START, LAST_DAY)
        self.assertEqual({row["business_date"] for row in rows}, TARGETS)
        nights = next(row for row in rows if row["business_date"] == LAST_DAY and row["metric_name"] == "间夜数")
        self.assertEqual(nights["value_day"], Decimal(2))
        self.assertEqual(nights["value_month"], Decimal(9))
        self.assertEqual(nights["value_year"], Decimal(len(days) + 1))

    def test_missing_eligible_day_is_still_an_error(self):
        with (patch.dict("os.environ", {ENV_KEY: CUTOFF.isoformat()}),
              self.assertRaises(ValueError)):
            merge_jl02(metrics(TARGETS), metrics({LAST_DAY}), "h1", "测试酒店", STAMP)

    def test_without_takeover_all_original_target_dates_are_written(self):
        dates = set(collection_dates(STAMP.date()))
        with patch.dict("os.environ", {ENV_KEY: ""}):
            rows = merge_jl02(metrics(dates), metrics(dates), "h1", "测试酒店", STAMP)
        self.assertEqual({row["business_date"] for row in rows}, dates)
        self.assertEqual(len(rows), len(dates) * len(CORE_METRICS))

    def test_writer_replaces_old_meituan_only_within_eligible_dates(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [(LAST_DAY, "间夜数", store.PREVIOUS_MEITUAN, STAMP - timedelta(days=1))]
        with (patch.dict("os.environ", {ENV_KEY: CUTOFF.isoformat()}), patch.object(store, "ensure_table")):
            store.write_jl02(metrics(TARGETS), connection=connection)

        params = [args.args[1] for args in cursor.execute.call_args_list]
        self.assertEqual(params[0], ("h1", CATEGORY, *sorted(TARGETS)))
        self.assertIn(("h1", store.PREVIOUS_MEITUAN, CATEGORY, LAST_DAY, "间夜数"), params)
        records = cursor.executemany.call_args.args[1]
        self.assertEqual({record["business_date"] for record in records}, TARGETS)
        connection.commit.assert_called_once()

    def test_writer_rejects_rows_from_before_takeover(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        with (patch.dict("os.environ", {ENV_KEY: CUTOFF.isoformat()}), patch.object(store, "ensure_table"),
              self.assertRaises(ValueError)):
            store.write_jl02(metrics(TARGETS | {date(2026, 10, 31)}), connection=connection)
        cursor.executemany.assert_not_called()
        connection.commit.assert_not_called()

    def test_no_dates_on_or_after_takeover_skips_both_api_calls(self):
        with (patch.dict("os.environ", {ENV_KEY: STAMP.date().isoformat()}),
              patch.object(jobs, "hotel_context", return_value=("h1", "测试酒店")),
              patch.object(jobs, "collect_performance") as collect_meituan,
              patch.object(jobs, "fetch_months") as fetch_months,
              patch.object(jobs, "fetch_daily") as fetch_daily):
            self.assertEqual(jobs.run_performance(lambda: STAMP), [])
        collect_meituan.assert_not_called()
        fetch_months.assert_not_called()
        fetch_daily.assert_not_called()

    def test_empty_target_plan_does_not_call_the_writer(self):
        with (patch.object(jobs, "run_performance", return_value=[]), patch.object(jobs, "write_jl02") as write,
              patch("builtins.print") as show):
            self.assertEqual(jobs.main_performance([]), 0)
        write.assert_not_called()
        self.assertTrue(show.call_args.args[0].startswith("SKIP [jl02]"))
