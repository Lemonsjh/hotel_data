import json
import unittest
from datetime import date, datetime
from unittest.mock import Mock, patch

from zhuzher_pms import guest_report as jd

DAY = date(2026, 12, 14)
STAMP = datetime(2026, 12, 15, 6)


def guest(room="101", name="甲", account="001", internal="11", main="1", count="1"):
    cells = ["大床", room, "结账离店", name, account, "1", internal, main, count]
    return "<tr>" + "".join(f"<td>{v}</td>" for v in cells) + "</tr>"


def detail(*guests, external=""):
    return (f'<input name="order.outOrders" value="{external}"><div id="guestList"><table>'
            + "".join(guests) + "</table></div>")


def page(items, total, index=1):
    response = Mock(status_code=200, content=b"{}")
    response.json.return_value = {"stateCode": "200", "resultObj": {
        "pageData": {"totalPage": (total + 49) // 50, "currentPage": str(index), "count": total},
        "tableBody": items}}
    return response


class GuestTests(unittest.TestCase):
    def setUp(self):
        fields = dict(orderid=23, room="101", housetype="大床", uname="甲", tel="***",
                      sdate="2026-12-12 12:00", edate="2026-12-14 01:30", oprice=89.5, comefrom_title="携程")
        self.item = dict(gid="23", horderid="11", room="101", sgStatus="2",
                         datalist=[dict(id=k, value=v) for k, v in fields.items()])
        self.extra = {("23", "101", fields["sdate"], fields["edate"]): ("普通房", "散客", "前台")}

    def rows(self, html, listed=()):
        return list(jd.guest_rows(self.item, html, self.extra, DAY, {}, listed))

    def test_companion_and_linked_rooms(self):
        html = detail(guest(count="2"), guest("101", "乙", "002", "12", "0", "2"),
                      guest("102", "丙", "003", "13"))
        rows = self.rows(html)
        self.assertEqual([(r["customer_name"], r["order_id"], r["main_checkin_person"]) for r in rows],
                         [("甲", "001", 1), ("乙", "001", 0)])
        self.assertEqual(rows[0]["member_level"], "散客")
        self.assertIsNone(rows[1]["customer_mobile"])
        self.assertIsNone(rows[1]["member_level"])
        self.assertEqual(len(self.rows(html, {("23", "12")})), 1)

    def test_external_id_and_unsettled(self):
        self.item["sgStatus"] = "4"
        row, = self.rows(detail(guest(), external="000123"))
        self.assertEqual(row["order_id"], "000123")
        self.assertEqual(row["checkin_status"], "退房未结")
        self.assertEqual(row["departure_time"].date(), DAY)
        self.assertEqual(row["room_price"], 89.5)

    def test_incomplete_details(self):
        for html in ("登录", detail(guest(room="102")), detail(guest(count="2"))):
            with self.assertRaises(ValueError):
                self.rows(html)

    def test_query_params_empty_and_pagination(self):
        session = Mock()
        session.post.return_value = page([], 0)
        self.assertEqual(list(jd.departures(session, DAY, "4")), [])
        params = json.loads(session.post.call_args.kwargs["data"]["queryCheckinParam"])
        self.assertEqual((params["sgStatus"], params["edate"]), ("4", "2026-12-14,2026-12-14"))
        session.post.side_effect = [page([self.item] * 50, 51), page([self.item], 51, 2)]
        self.assertEqual(len(list(jd.departures(session, DAY, "2"))), 51)

    def test_incomplete_page_prevents_write(self):
        with (patch.object(jd, "report_session") as reports, patch.object(jd.requests, "Session") as session,
              patch.dict(jd.os.environ, ZHUZHER_COOKIE="example"), patch.object(jd, "sync_guest_details") as write,
              patch.object(jd, "datetime") as clock, patch.object(jd.sys, "argv", ["guest_report.py"])):
            clock.now.return_value = STAMP
            reports.return_value.__enter__.return_value = (Mock(), {"hotel_name": "示例"})
            session.return_value.__enter__.return_value.post.return_value = page([self.item], 2)
            with self.assertRaisesRegex(ValueError, "分页"):
                jd.main()
            write.assert_not_called()
