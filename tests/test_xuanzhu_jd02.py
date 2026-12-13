from datetime import datetime
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from OTA采集服务 import collection_schema
from xuanzhu_pms import xuanzhu_jd02 as jd


STAMP = datetime(2026, 12, 13, 11)
DAY = STAMP.date() - jd.DAY
ORDER = dict(customer_id="1", customer_name="张*", customer_mobile="", guest_source="OTA")
GUEST = dict(checkTransId="CK1", guestId=1, guestName="甲", reportDate="2026-12-11", shopId="42")


class GuestTests(unittest.TestCase):
    def test_actual_departure_not_planned(self):
        headers = "状态 入住人 手机号码 宾客类型 预定来源 入住时间 预离时间 退房时间 房型 房号 入住类型 首晚房费 入住单号".split()
        values = ["已退房", '<a onclick="openPersonHome(1)">张*</a>', "", "OTA", "美团",
                  "2026-12-11 18:30:00", "2026-12-13 14:00:00", "2026-12-12 10:00:00",
                  "大床房", "0101", "全天房", "0.00", """<a onclick="showCheckTransIdAndBookNos('CK1')">查看</a>"""]
        html = ('已退房<span class="optCount">1</span><input name="pageNo" value="1">'
                + "".join(f"<th>{k}</th>" for k in headers) + "<tr>"
                + "".join(f"<td>{v}</td>" for v in values) + "</tr>")
        with patch.object(jd, "request", return_value=Mock(text=html)):
            row = jd.departures(None, DAY)["CK1"]
        self.assertEqual(row["departure_time"].date(), DAY)
        self.assertEqual(row["room_price"], 0)
        self.assertEqual(row["customer_id"], "1")
        inhouse = html.replace("已退房<span", "在住<span").replace("已退房", "今日在住").replace('value="1"', 'value=""')
        self.assertEqual(jd.cashier_page(inhouse, 1, "在住")[1][0][0], "CK1")
        with self.assertRaises(ValueError):
            jd.cashier_page(inhouse, 1)
        with self.assertRaises(ValueError):
            jd.cashier_page(html.replace(">1</span>", ">2</span>"), 1)

    def test_multiple_guests_deduplicated_across_days(self):
        guests = [GUEST, dict(GUEST, guestId=2), dict(GUEST, checkTransId="CK2"),
                  dict(GUEST, reportDate="2026-12-12", guestName="乙")]
        rows = jd.build_rows({"CK1": ORDER}, guests, "hotel", "测试", STAMP)
        self.assertEqual([r["customer_id"] for r in rows], ["1", "2"])
        self.assertEqual(rows[0]["customer_name"], "乙")
        self.assertEqual(rows[0]["business_date"], DAY)

    def test_short_stay_uses_registered_guest_only(self):
        rows = jd.build_rows({"CK1": ORDER}, [], "hotel", "测试", STAMP)
        self.assertEqual(rows[0]["customer_name"], "张*")
        with self.assertRaises(ValueError):
            jd.build_rows({"CK1": dict(ORDER, customer_id=None)}, [], "hotel", "测试", STAMP)

    def test_missing_page_or_wrong_hotel_fails(self):
        result = dict(pageNo=1, pageCount=1, recordCount=2, data=[GUEST])
        for response in (result, dict(result, recordCount=1, data=[dict(GUEST, shopId="43")])):
            with self.assertRaises(ValueError):
                list(jd.guest_pages(Mock(return_value=response), DAY, DAY, "42"))

    def test_schema_and_early_skip(self):
        tables = collection_schema.required_tables("pms_fetch", [("xuanzhu", Path(jd.__file__), [])])
        self.assertIn("jd02_guest_stay_detail", tables)
        with patch.object(jd, "now_shanghai", return_value=STAMP.replace(hour=4)), patch.object(jd, "collect") as fetch:
            self.assertEqual(jd.main([]), 0)
            fetch.assert_not_called()
