import unittest
from datetime import date
from decimal import Decimal
from html import escape

from bdx_pms.manager_daily import _check_heading, _daily_metrics, _monthly_totals
from bdx_pms.report_viewer import report_rows


DAY = date(2026, 12, 1)


def table(rows):
    return "<table>" + "".join(
        "<tr>" + "".join(f"<td>{escape(value)}</td>" for value in row) + "</tr>" for row in rows
    ) + "</table>"


def report(*, hotel="测试酒店", day=DAY, nights="35.50", bookings="3.00"):
    return {
        "pagesCount": 3,
        "pagesArray": [
            {"content": table([
                (hotel,), ("1/3 页 Page",), ("经理日报表二",), ("打印时间",), (f"日期：{day} 至：{day}",),
                ("【房租合计】", "", "2,836.24", "", "2,812.61"),
            ])},
            {"content": table([
                ("客房分析", "客房总房数", "49.00", "50.00"), ("空房数", "13.00", "18.00"),
                ("房间出租数", nights, "31.00"), ("出租率(%)", "72.45", "62.00"),
                ("平均房价", "79.89", "90.73"), ("RevPAR", "57.88", "56.25"),
                ("预订信息", "预订笔数", bookings, "4.00"),
            ])},
            {"content": table([("客类分析", "长包")])},
            "viewer stylesheet",
        ],
    }


def _parse_report(payload, day, hotel):
    rows = report_rows(payload)
    _check_heading(rows, day, hotel)
    return _daily_metrics(rows)


class ManagerDailyTests(unittest.TestCase):
    def test_reads_native_values_instead_of_previous_year_or_recomputing(self):
        metrics = _parse_report(report(), DAY, "测试酒店")
        self.assertEqual(metrics, {
            "room_count": 49, "room_nights": Decimal("35.50"), "room_revenue": Decimal("2836.24"),
            "occupancy_rate": Decimal("72.45"), "adr": Decimal("79.89"), "revpar": Decimal("57.88"),
            "sold_rooms": None, "remaining_rooms": 13, "orders_today": 3,
        })

    def test_preserves_missing_order_count_and_integer_sold_rooms(self):
        metrics = _parse_report(report(nights="36.00", bookings=""), DAY, "测试酒店")
        self.assertEqual(metrics["sold_rooms"], 36)
        self.assertIsNone(metrics["orders_today"])

    def test_rejects_foreign_hotel_and_incomplete_or_wrong_day(self):
        with self.assertRaisesRegex(ValueError, "酒店、日期或标题不符"):
            _parse_report(report(hotel="其他酒店"), DAY, "测试酒店")
        with self.assertRaisesRegex(ValueError, "酒店、日期或标题不符"):
            _parse_report(report(day=date(2025, 12, 1)), DAY, "测试酒店")
        partial = report()
        partial["pagesArray"].pop(2)
        with self.assertRaisesRegex(ValueError, "页数不完整"):
            _parse_report(partial, DAY, "测试酒店")

    def test_rejects_absent_daily_metric_when_comparison_exists(self):
        with self.assertRaisesRegex(ValueError, "房间出租数缺失或重复"):
            _parse_report(report(nights=""), DAY, "测试酒店")

    def test_monthly_metrics_use_selected_year_cumulative_columns(self):
        rows = [[{0: "【房租合计】", 2: "115.00", 5: "11,200.50", 7: "12,300.00"}], [
            {0: "客房分析", 1: "客房总房数", 2: "49.00", 4: "800.00", 5: "900.00"},
            {0: "房间出租数", 1: "29.00", 3: "486.50", 4: "411.00"},
        ]]
        self.assertEqual(_monthly_totals(rows), {
            "room_count": Decimal("800.00"), "room_nights": Decimal("486.50"),
            "room_revenue": Decimal("11200.50"),
        })
