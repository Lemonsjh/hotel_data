import unittest
from datetime import date, datetime
from decimal import Decimal
from html import escape

from bdx_pms.rent_detail import _parse_rent_detail


DAY = date(2026, 12, 1)
HOTEL = "测试酒店"
HEADERS = {
    0: "客类", 1: "房号", 2: "房型", 3: "团名", 5: "姓名", 6: "协议单位", 7: "入住日期", 8: "离店日期",
    9: "房价", 10: "间夜", 11: "夜租", 12: "全日租", 13: "半日租", 14: "房租调整", 16: "钟点房",
    18: "加床费", 19: "小时租", 20: "其它房租", 22: "备注",
}


def page(index, count, *rows, day=DAY):
    markup = ["<table>"]
    for row in ({4: HOTEL}, {10: f"{index}/{count} 页 Page"}, {4: "房租日报表"},
                {0: f"工作日期：{day} 至：{day} 类型：全部"}, HEADERS, *rows):
        markup.append("<tr>")
        for column in range(max(key for key in row if isinstance(key, int)) + 1):
            value = escape(row.get(column, ""))
            if column == 1 and "href" in row:
                value = f'<a href="{escape(row["href"])}">{value}</a>'
            markup.append(f"<td>{value}</td>")
        markup.append("</tr>")
    return "".join(markup) + "</table>"


class RentDetailTests(unittest.TestCase):
    def test_preserves_multi_page_stays_zero_nights_fractional_nights_and_signed_charges(self):
        first = {
            0: "散客", 1: "001", 2: "测试大床房", 5: "测试宾客", 6: "测试旅行社",
            7: "2026年11月29日 0:16", 8: "2026年12月2日 14:00", 9: "160.00", 10: "1.50", 11: "165.00", 14: "-5.00",
        }
        hourly = {0: "中介", 1: "002", 2: "测试双床房", 9: "50.00", 10: "0", 16: "50.00"}
        totals = {0: "全部合计：", 2: "房租小计：210.00", 10: "1.50", 11: "165.00", 14: "-5.00", 16: "50.00"}
        rows = _parse_rent_detail([
            page(1, 2, first, {0: "散客小计：", 2: "房租小计：160.00"}), page(2, 2, hourly, totals),
        ], DAY, HOTEL)
        self.assertEqual(rows[0], {
            "room_no": "001", "room_type_name": "测试大床房", "guest_name": "测试宾客", "customer_source": "散客",
            "company_name": "测试旅行社", "checkin_no": None, "checkin_time": datetime(2026, 11, 29, 0, 16),
            "checkout_time": datetime(2026, 12, 2, 14),
            "room_daily_price": Decimal("160.00"), "room_nights": Decimal("1.50"),
            "charges": {"夜租": Decimal("165.00"), "房租调整": Decimal("-5.00")},
        })
        self.assertEqual(rows[1]["room_nights"], Decimal(0))
        self.assertIsNone(rows[1]["checkout_time"])
        self.assertEqual(rows[1]["charges"], {"钟点房": Decimal("50.00")})

    def test_checkout_date_wrapped_by_report_viewer(self):
        stay = {1: "001", 2: "测试房", 8: "2026年12月3日 7:59"}
        total = {0: "全部合计：", 2: "房租小计：0.00"}
        html = page(1, 1, stay, total).replace("日 7:59", "日<br>7:59")
        rows = _parse_rent_detail([html], DAY, HOTEL)
        self.assertEqual(rows[0]["checkout_time"], datetime(2026, 12, 3, 7, 59))

    def test_empty_stays_require_report_specific_zero_total(self):
        self.assertEqual(_parse_rent_detail([page(1, 1, {0: "全部合计：", 2: "房租小计：0.00"})], DAY, HOTEL), [])
        with self.assertRaisesRegex(ValueError, "缺少唯一的全部合计"):
            _parse_rent_detail([page(1, 1)], DAY, HOTEL)

    def test_rejects_wrong_page_number_day_or_hotel(self):
        for rows, hotel in ((page(2, 2), HOTEL), (page(1, 1, day=date(2026, 12, 2)), HOTEL), (page(1, 1), "其他酒店")):
            with self.subTest(hotel=hotel):
                with self.assertRaisesRegex(ValueError, "酒店、日期或页码不符"):
                    _parse_rent_detail([rows], DAY, hotel)

    def test_totals_reconcile_each_subject_even_if_grand_rent_matches(self):
        detail = {1: "001", 2: "测试大床房", 10: "1.00", 11: "160.00"}
        totals = {0: "全部合计：", 2: "房租小计：160.00", 10: "1.00", 12: "160.00"}
        with self.assertRaisesRegex(ValueError, "房租或收费科目与全部合计不符"):
            _parse_rent_detail([page(1, 1, detail, totals)], DAY, HOTEL)

    def test_same_room_rows_keep_distinct_native_checkin_numbers_from_room_links(self):
        stay = {1: "001", 2: "测试大床房", 10: "1.00"}
        first = {**stay, "href": "javascript:fn_Getroominfro('001','00041','1','report')"}
        second = {**stay, "href": "javascript:fn_Getroominfro('001','00042','1','report')"}
        totals = {0: "全部合计：", 2: "房租小计：0.00", 10: "2.00"}
        rows = _parse_rent_detail([page(1, 1, first, second, totals)], DAY, HOTEL)
        self.assertEqual([row["checkin_no"] for row in rows], ["00041", "00042"])
        second["href"] = "javascript:fn_Getroominfro('002','00042','1','report')"
        with self.assertRaisesRegex(ValueError, "入住编号链接与房号不符"):
            _parse_rent_detail([page(1, 1, first, second, totals)], DAY, HOTEL)
