import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch
from datetime import datetime, timedelta
from decimal import Decimal

from bdx_pms.room_revenue_storage import COLUMNS, TABLE
from tests.test_bdx_room_revenue_storage import RevenueDatabase
from zhuzher_pms import revenue_report as rs


class RevenueTests(unittest.TestCase):
    def setUp(self):
        self.stamp = datetime(2026, 12, 15, 7)
        self.day = self.stamp.date() - timedelta(days=1)
        self.base = dict(hotel_id="demo", hotel_name="示例", snapshot_time=self.stamp, source_platform=rs.SOURCE)
        self.line = ["", "前台", "101", "夜核房费", "group", "", "account", "门店", "101",
                     "大床", "", "", "", "90", "0", "2026-12-15 06:00", "否", "", ""]
        self.table = [[], [], [], ["", "开始营业日：", str(self.day)], [], ["", "结束营业日：", str(self.day)],
                      ["", *rs.HEADER, ""], self.line, ["", "合计：", "90"]]

    def test_channel_then_account(self):
        row, = rs.charges(self.table, self.day, self.base)
        self.assertEqual(row["business_date"], self.day)
        self.assertEqual(row["order_id"], "account")
        self.line[5] = "0012345678901234567"
        row, = rs.charges(self.table, self.day, self.base)
        self.assertEqual(row["order_id"], self.line[5])
        self.line[5] = self.line[6] = ""
        with self.assertRaises(ValueError):
            rs.charges(self.table, self.day, self.base)

    def test_credit_kept_and_repeated_write(self):
        credit = self.line.copy()
        credit[13] = "-20"
        self.table.insert(-1, credit)
        self.table[-1][2] = "70"
        rows = rs.charges(self.table, self.day, self.base)
        rs.reconcile(rows, self.day, dict(room_revenue=70, room_nights=1))
        rs.distinguish_entries(rows)
        self.assertNotEqual(rows[0]["source_payment_id"], rows[1]["source_payment_id"])
        db = RevenueDatabase(TABLE, dict.fromkeys(COLUMNS))
        self.addCleanup(db.db.close)
        for _ in range(2):
            rs.sync_mysql(rows, "demo", self.stamp, initialized=True, connection=db,
                          source=rs.SOURCE, mapping_platform="pms_zhuzher")
        self.assertEqual(len(db.contents(TABLE)), 2)

    def test_mismatches(self):
        rows = rs.charges(self.table, self.day, self.base)
        for revenue, nights in [(89, 1), (90, 2)]:
            with self.assertRaisesRegex(ValueError, "JY01"):
                rs.reconcile(rows, self.day, dict(room_revenue=revenue, room_nights=nights))
        self.table[-1][2] = "0"
        with self.assertRaisesRegex(ValueError, "合计不符"):
            rs.charges(self.table, self.day, self.base)
        with self.assertRaisesRegex(ValueError, "营业日"):
            rs.charges(self.table, self.stamp.date(), self.base)

    def test_rates_and_stay_match_by_room_and_group(self):
        rows = rs.charges(self.table, self.day, self.base)
        rate = ["", "2026/12/14", "group", "101"] + [""] * 6 + ["大床", "120", "89.5", "协议"] + [""] * 5
        rs.add_prices(rows, [[], [], [], ["", "营业日期：2026-12-14"], [], [], rate], self.day)
        self.assertEqual(rows[0]["room_daily_price"], Decimal("89.5"))
        self.assertEqual(rows[0]["rack_rate"], 120)
        other = dict(rows[0], room_type_name="双床", rack_rate=None, room_daily_price=None)
        rs.add_prices([other], [[], [], [], ["", "营业日期：2026-12-14"], [], [], rate], self.day)
        self.assertIsNone(other["rack_rate"])
        self.assertIsNone(other["room_daily_price"])
        stay = ["", "group", "101", "", "", "", "2026-12-14 14:00", "2026-12-15 07:00"] + [""] * 13
        table = [[], [], [], ["", "离店营业日期自：2026-12-14 至 2026-12-15"], [], [], stay]
        with (patch.object(rs, "front_desk", return_value=nullcontext((Mock(), self.stamp, "demo", "示例"))),
              patch.object(rs, "orders", return_value=[])):
            rs.add_stays(rows, table, self.day, self.stamp.date(), "示例")
        self.assertEqual(rows[0]["checkout_time"], self.stamp)

    def test_moved_room_uses_account_not_channel_or_original_room(self):
        self.line[5] = "channel"
        row, = rs.charges(self.table, self.day, self.base)
        # 前一日两间联房共用客单，当天只有换房后的客人。不能跨日套用付款房的时间。
        prior = self.day - timedelta(days=1)
        rows = [row, dict(row), dict(row, account="other"),
                dict(row, business_date=prior), dict(row, business_date=prior, room_no="102")]
        stay = ["", "group", "101", "", "", "", "2026-12-12 12:00", "2026-12-14 07:00"] + [""] * 13
        table = [[], [], [], ["", "离店营业日期自：2026-12-14 至 2026-12-15"], [], [], stay]
        live = ["group"] + [""] * 7 + ["102"] + [""] * 6 + ["2026-12-14 11:00", "", "在住"]
        get = Mock(return_value='<div id="guestList"><table><tr><td>大床</td><td>102</td>'
                                '<td>在住</td><td></td><td>account</td></tr></table></div>')
        with (patch.object(rs, "front_desk", return_value=nullcontext((get, self.stamp, "demo", "示例"))),
              patch.object(rs, "orders", return_value=[live])):
            rs.add_stays(rows, table, self.day, self.stamp.date(), "示例")
        get.assert_called_once_with("addneworder.html", {"signid": "group"})
        self.assertEqual([r["checkin_time"] for r in rows[:2]], [datetime(2026, 12, 14, 11)] * 2)
        self.assertEqual(row["room_no"], "101")
        self.assertIsNone(row["checkout_time"])
        self.assertEqual(rows[2]["checkin_time"], datetime(2026, 12, 12, 12))
        self.assertEqual(rows[3]["checkin_time"], datetime(2026, 12, 12, 12))
        self.assertEqual(rows[4]["checkin_time"], datetime(2026, 12, 14, 11))
