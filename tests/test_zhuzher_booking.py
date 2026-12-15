import unittest
from datetime import datetime
from unittest.mock import Mock

from tests.test_zhuzher_rooms import page
from zhuzher_pms import booking_report as jd


class BookingTests(unittest.TestCase):
    stamp = datetime(2026, 12, 15, 9)

    def setUp(self):
        self.row = {0: "123", 1: "携程", 2: "前台", 3: "预订人", 8: "双床", 9: "100",
                    10: "无担保", 12: "2026-12-15 15:00", 13: "2026-12-18 14:00",
                    14: "1", 16: "预订：1"}

    def collect(self, get, initial=False):
        return jd.collect(get, self.stamp, "demo", "测试", jd.booking_windows(self.stamp.date(), initial))

    def test_overlap_and_grouping(self):
        self.row.update({9: "<div>100<br>100<br>120<br>120</div>......", 14: "4", 16: "预订：4",
                         12: "<br>".join(["2026-12-15 15:00"] * 3 + ["2026-12-16 15:00"]),
                         13: "<br>".join([self.row[13]] * 4)})
        get = Mock(return_value=page(self.row))
        rows = self.collect(get, True)
        self.assertEqual([(r["arrival_time"].day, r["room_price"], r["room_count"]) for r in rows],
                         [(15, 100, 2), (15, 120, 1), (16, 120, 1)])
        self.assertEqual(rows[0]["contact"], "预订人")
        self.assertEqual(rows[0]["guest_source"], "携程")
        args = [v for k, v in get.call_args.args[1] if k == "paraStrin"]
        self.assertEqual(args[3:9], ["0", "2026-12-16", "", "2027-01-14", "", ""])

    def test_unpriced_cancelled_and_noshow(self):
        for status in ("取消", "NoShow"):
            self.row.update({9: "<div></div>......", 16: status + "：1"})
            row, = self.collect(Mock(return_value=page(self.row)))
            self.assertIsNone(row["room_price"])
            self.assertEqual(row["booking_status"], status)

    def test_empty_and_invalid(self):
        empty = '<table id="datalist"><tbody></tbody></table>未查询到记录'
        self.assertEqual(self.collect(Mock(return_value=empty)), [])
        with self.assertRaisesRegex(ValueError, "房数"):
            self.collect(Mock(return_value=page(self.row | {9: ""})))
        html = page(self.row, 2)
        tr = html[html.index("<tr>"):html.index("</tbody>")]
        with self.assertRaisesRegex(ValueError, "分页重复"):
            self.collect(Mock(return_value=html.replace(tr, tr * 2)))
        with self.assertRaisesRegex(ValueError, "分页信息"):
            self.collect(Mock(side_effect=[page(self.row), "登录"]), True)
