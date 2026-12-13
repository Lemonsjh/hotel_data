from datetime import date
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from OTA采集服务.collection_schema import required_tables
from xuanzhu_pms import xuanzhu_jd01 as jd


DAY = date(2026, 12, 13)
BLOCK = """
<div class="status_div" style="">正常</div><table><tr><td>餐券</td></tr></table>
<!--预订人start--><td><div>甲</div><div>手机</div></td><!--预订人end-->
<!--类型、详情start--><div>OTA</div><div class="text_overflow">携程</div><!--类型详情end-->
<input id="arriveTime_YD1" value="2026-12-13 14:00:00">
<input id="leaveTime_YD1" value="2026-12-14 12:00:00">
<!--房型房号start--><div class="room_type_center_overflow">大床房x2</div>
<div class="room_type_center_overflow">双床房x1</div>
<div slot="content"><div class="room_type_center_overflow">大床房x2</div></div><!--房型房号end-->
<!--已付款start-->300.00<!--已付款end-->
<!--平均房价--><a>100.00</a><!--入住类型-->
<!--预订时间--><div>26-12-10</div><div>10:00:00</div><!--操作-->
"""


def page(total, number=1, block=None):
    return (f'<input name="pageNo" value="{number}"><a class="optItem-active">正常</a>'
            f'<a class="optItem-active">自定义<span class="optCount">{total}</span></a>'
            + ("<!--状态start-->" + block if block else ""))


class BookingTests(unittest.TestCase):
    def test_multitype(self):
        rows = list(jd.parse_order(BLOCK, DAY, DAY))
        self.assertEqual([(r["room_type_name"], r["room_count"], r["prepayment"]) for r in rows],
                         [("大床房", 2, Decimal("300")), ("双床房", 1, None)])
        self.assertEqual(rows[0]["order_id"], "YD1")
        self.assertEqual(rows[0]["contact"], "甲")
        self.assertEqual(rows[0]["guest_source"], "携程")
        self.assertEqual(rows[0]["booking_status"], "预订中")

    def test_bad_status_date_or_count(self):
        for block in [BLOCK.replace("正常", "取消"), BLOCK.replace("12-13", "12-14"), BLOCK.replace("x2", "x0")]:
            with self.assertRaises(ValueError):
                list(jd.parse_order(block, DAY, DAY))

    def test_pages_and_duplicate(self):
        for second in [BLOCK.replace("YD1", "YD2"), BLOCK]:
            with patch.object(jd, "PAGE_SIZE", 1), patch.object(jd, "request", side_effect=[
                Mock(text=page(2, 1, BLOCK)), Mock(text=page(2, 2, second))
            ]):
                if second == BLOCK:
                    with self.assertRaises(ValueError):
                        jd.fetch_window(None, DAY, DAY)
                else:
                    self.assertEqual(len(jd.fetch_window(None, DAY, DAY)), 4)

    def test_empty_requires_explicit_zero(self):
        self.assertEqual(jd.parse_page(page(0), 1), (0, []))
        for html in ["", page(1), page(0, 2), page(0, 1, BLOCK)]:
            with self.assertRaises(ValueError):
                jd.parse_page(html, 1)

    def test_schema_and_separate_initial_marker(self):
        self.assertIn("jd01_booking_detail", required_tables("pms_fetch", [("xuanzhu", Path(jd.__file__), [])]))
        self.assertNotEqual(jd.initial_marker("a", "b"), jd.initial_marker("a", "b", provider="xuanzhu"))
