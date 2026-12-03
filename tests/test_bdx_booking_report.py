import unittest
from datetime import date, datetime
from unittest.mock import Mock, patch

from bdx_pms import booking_report as report


DAY = date(2026, 12, 2)


class BookingReportTests(unittest.TestCase):
    def test_completed_paging_accepts_distinct_rooms_on_the_same_booking_detail(self):
        first = {"BookDetailID": "detail", "CheckInfoID": "room1"}
        second = {"BookDetailID": "detail", "CheckInfoID": "room2"}
        pages = [
            {"pageNow": 1, "pageCount": 2, "total": 2, "data": [first]},
            {"pageNow": 2, "pageCount": 2, "total": 2, "data": [second]},
        ]
        with patch.object(report, "request_page", side_effect=pages):
            self.assertEqual(report.fetch_window(Mock(), DAY, DAY), [first, second])
        with patch.object(report, "request_page", side_effect=[pages[0], {**pages[1], "data": [first]}]):
            with self.assertRaisesRegex(ValueError, "预订明细重复"):
                report.fetch_window(Mock(), DAY, DAY)
        with patch.object(report, "request_page", return_value={"pageNow": 1, "pageCount": 0, "total": 0, "data": []}):
            self.assertEqual(report.fetch_window(Mock(), DAY, DAY), [])

    def test_orders_use_expected_arrival_and_keep_different_prices_separate(self):
        base = {
            "PmsID": "demo","CheckInDate": "2026-12-02T00:00:00", "CheckInDateTime": "2026-12-03T02:00:00",
            "CheckOutDate": "2026-12-03T00:00:00", "RoomCount": 1, "CancelCount": 0,
            "No": "B001", "RoomTypeName": "标准房", "Status": 2, "Price": 100,
        }
        items = [base, base.copy(), {**base, "Price": 120}, {**base, "Status": 4}]
        rows = report.transform(items, DAY, DAY, "hotel", "demo", "示例酒店", datetime(2026, 12, 2, 12))
        self.assertEqual([(r["order_id"], r["arrival_time"].date(), r["room_price"], r["room_count"]) for r in rows],
                         [("B001", DAY, 100, 2), ("B001", DAY, 120, 1)])
