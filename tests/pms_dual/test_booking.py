"""双 PMS 的预订采集和事务使用相同的日期窗口。"""
import unittest
from datetime import date, datetime
from unittest.mock import MagicMock, call, patch

from meituan_pms.booking_report import initial_marker
from pms_dual.business import SOURCE
from pms_dual.jobs import main_bookings, run_bookings
from pms_dual.store import write_jd01


STAMP = datetime(2026, 12, 9, 14)
TODAY = STAMP.date()
FIRST = date(2026, 11, 10)
TOMORROW = date(2026, 12, 10)
LAST = date(2027, 1, 8)


class BookingTests(unittest.TestCase):
    def test_both_platforms_share_initial_and_routine_windows(self):
        marker = MagicMock()
        marker.is_file.side_effect = [False, True]
        with patch("pms_dual.jobs.hotel_context", return_value=("h1", "测试酒店")), \
             patch("pms_dual.jobs.initial_marker", return_value=marker), patch("pms_dual.jobs.remember"), \
             patch("pms_dual.jobs.collect_bookings", return_value=([], STAMP)) as meituan, \
             patch("pms_dual.jobs.fetch_reservations", return_value=[]) as rezen:
            self.assertEqual(run_bookings(clock=lambda: STAMP), ([], STAMP, (FIRST, LAST), marker))
            self.assertEqual(run_bookings(clock=lambda: STAMP), ([], STAMP, (TODAY, LAST), None))
        self.assertEqual([item.kwargs["windows"] for item in meituan.call_args_list],
                         [[(FIRST, TODAY), (TOMORROW, LAST)], [(TODAY, LAST)]])
        self.assertEqual(rezen.call_args_list, [call(FIRST, TODAY), call(TOMORROW, LAST), call(TODAY, LAST)])
        marker.touch.assert_not_called()

    def test_first_booking_marker_is_isolated_by_provider_and_rezen_hotel(self):
        left = initial_marker("h1", "123")
        dual = initial_marker("h1", "123", provider="pms_dual", source_ids=("one", "酒店 A"))
        other = initial_marker("h1", "123", provider="pms_dual", source_ids=("one", "酒店 B"))
        self.assertEqual(dual.parent.name, "pms_dual")
        self.assertNotEqual(left, dual)
        self.assertNotEqual(dual, other)

    def test_empty_result_marks_first_pass_only_after_database_commit(self):
        marker = MagicMock()
        result = ([], STAMP, (FIRST, LAST), marker)
        with patch("pms_dual.jobs.run_bookings", return_value=result), \
             patch("pms_dual.jobs.write_jd01", side_effect=[RuntimeError("数据库写入失败"), None]) as write:
            self.assertEqual(main_bookings(["--dry-run"]), 0)
            write.assert_not_called()
            self.assertEqual(main_bookings([]), 1)
            marker.touch.assert_not_called()
            self.assertEqual(main_bookings([]), 0)
        write.assert_called_with([], STAMP, (FIRST, LAST))
        marker.touch.assert_called_once()

    def test_empty_routine_refresh_replaces_only_today_through_day_30(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        with patch("pms_dual.store.ensure_table"), patch.dict("os.environ", {"HOTEL_ID": "h1"}):
            write_jd01([], STAMP, (TODAY, LAST), connection=connection)
        self.assertEqual(cursor.execute.call_args_list[0].args[1],
                         ("h1", SOURCE, datetime(2026, 12, 9), datetime(2027, 1, 9)))
        self.assertEqual(cursor.execute.call_args_list[1].args[1], ("h1", SOURCE, datetime(2026, 9, 11)))
        cursor.executemany.assert_not_called()
        connection.commit.assert_called_once()
