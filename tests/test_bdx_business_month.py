import unittest
from decimal import Decimal

from bdx_pms.business_month import _parse_month


def pages(*, hotel="测试酒店", room_days="1470.00", nights="1,054.50", rent="85,597.36", include_month=True):
    rows = [
        {4: hotel}, {10: "1/1 页 Page"}, {15: "打印时间"}, {6: "营业分析报表月统计"},
        {0: "楼座：全部 年：2026 月：11 到月：11"},
        {0: "月份", 1: "总房数", 2: "间夜数", 5: "过夜房", 9: "总房费", 10: "平均房价", 12: "出租率", 18: "REPAR"},
        {0: "合计：", 2: nights, 9: rent},
    ]
    if include_month:
        rows.insert(6, {0: "2026-11", 1: room_days, 2: nights, 5: "1042", 9: rent,
                        10: "81.21", 12: "71.70", 18: "58.23"})
    return [rows]


class BusinessMonthTests(unittest.TestCase):
    def test_uses_native_month_row_and_preserves_fractional_nights(self):
        result = pages()
        result[0][6][10] = "-"
        self.assertEqual(_parse_month(result, 2026, 11, "测试酒店"), {
            "room_count": 1470, "room_nights": Decimal("1054.50"), "room_revenue": Decimal("85597.36"),
        })

    def test_zero_sales_with_inventory_is_valid(self):
        self.assertEqual(_parse_month(pages(nights="0", rent="0"), 2026, 11, "测试酒店")["room_count"], 1470)

    def test_no_explicit_capacity_or_sales_is_absent(self):
        for include_month in (True, False):
            with self.subTest(include_month=include_month):
                self.assertIsNone(_parse_month(pages(room_days="0", nights="0", rent="0",
                                                     include_month=include_month), 2026, 11, "测试酒店"))

    def test_rejects_mismatched_hotel_selected_month_and_month_row(self):
        with self.assertRaisesRegex(ValueError, "酒店、月份或楼座不符"):
            _parse_month(pages(hotel="其他酒店"), 2026, 11, "测试酒店")
        with self.assertRaisesRegex(ValueError, "酒店、月份或楼座不符"):
            _parse_month(pages(), 2025, 11, "测试酒店")
        result = pages()
        result[0][6][0] = "2025-11"
        with self.assertRaisesRegex(ValueError, "营业月份不符或重复"):
            _parse_month(result, 2026, 11, "测试酒店")

    def test_rejects_incomplete_requested_month_even_when_totals_exist(self):
        result = pages()
        del result[0][6][9]
        with self.assertRaises(ValueError):
            _parse_month(result, 2026, 11, "测试酒店")
