import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

from bdx_pms import guest_report as report


SNAPSHOT = datetime(2026, 12, 2, 11)
DAY = date(2026, 12, 1)
ITEM = {"BookNo": "PMS001", "RoomNo": "201", "RoomType": "大床房", "Name": "示例主客",
        "CheckInDateTime": "11/30/2026 20:30:15", "CheckOutDateTime": "12/01/2026 08:21:37",
        "Price": "100.50", "StatusName": "离店", "CompanyName": "携程", "Channel": "网络",
        "CreateStaffName": "操作员", "CertificateNumber": "仅测试"}


class GuestReportTests(unittest.TestCase):
    def test_actual_checkout_and_per_guest_rows_with_same_booking(self):
        items = [ITEM, {**ITEM, "Name": "示例同住人", "Price": "0"},
                 {**ITEM, "BookNo": 0, "CompanyName": "美团/携程"}]
        rows = report.transform(items, DAY, SNAPSHOT, "demo", "示例酒店")
        self.assertEqual([row["order_id"] for row in rows], ["PMS001", "PMS001", None])
        self.assertEqual([row["customer_name"] for row in rows[:2]], ["示例主客", "示例同住人"])
        self.assertEqual([row["room_price"] for row in rows[:2]], [Decimal("100.50"), Decimal(0)])
        self.assertEqual(rows[0]["arrival_time"], datetime(2026, 11, 30, 20, 30, 15))
        self.assertEqual(rows[0]["departure_time"], datetime(2026, 12, 1, 8, 21, 37))
        self.assertEqual(rows[0]["checkin_status"], "已退房")
        self.assertEqual(rows[0]["order_source"], "网络")
        self.assertEqual([row["guest_source"] for row in rows], ["携程", "携程", None])
        self.assertNotIn("id_card_number", rows[0])

    def test_overnight_checkout_keeps_business_day_and_actual_time(self):
        overnight = {**ITEM, "CheckOutDate": "12/01/2026 00:00:00", "CheckOutDateTime": "12/02/2026 01:14:03"}
        rows = report.transform([ITEM, overnight], DAY, SNAPSHOT, "demo", "示例酒店")
        self.assertEqual([row["business_date"] for row in rows], [DAY, DAY])
        self.assertEqual(rows[1]["departure_time"], datetime(2026, 12, 2, 1, 14, 3))

    def test_wrong_date_or_unconfirmed_stay_is_not_saved(self):
        for changes in ({"CheckOutDateTime": "12/02/2026 08:21:37"}, {"StatusName": "在住"},
                        {"CheckOutDate": "12/02/2026 00:00:00"}, {"CheckOutDate": ""},
                        {"CheckOutDate": "12/01/2026 00:00:00", "CheckOutDateTime": "12/02/2026 12:00:00"},
                        {"CheckOutDate": "12/01/2026 00:00:00", "CheckOutDateTime": "11/30/2026 23:00:00"},
                        {"CheckInDateTime": "12/01/2026 10:21:37"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                report.transform([{**ITEM, **changes}], DAY, SNAPSHOT, "demo", "示例酒店")
        self.assertEqual(report.transform([], DAY, SNAPSHOT, "demo", "示例酒店"), [])

    def test_waits_for_night_audit_before_reading_or_replacing_yesterday(self):
        with (patch.object(report, "authenticate", return_value="示例酒店"),
              patch.object(report, "business_day", return_value=DAY),
              patch.object(report, "fetch_departures") as fetch):
            rows = report.collect("demo", "code", "user", "pw", "示例酒店", snapshot=SNAPSHOT)
            self.assertIsNone(rows)
            fetch.assert_not_called()
        with (patch.object(report, "collect", return_value=rows),
              patch.object(report, "sync_guest_details") as sync,
              patch("builtins.print") as output):
            self.assertEqual(report.main([]), 0)
            self.assertTrue(output.call_args.args[0].startswith("SKIP [jd02]"))
            sync.assert_not_called()

    def test_request_selects_actual_checkout_and_companions(self):
        session = MagicMock()
        session.post.return_value.status_code = 200
        session.post.return_value.json.return_value = [ITEM]
        self.assertEqual(report.fetch_departures(session, DAY), [ITEM])
        query = session.post.call_args.kwargs["data"]
        self.assertEqual((query["Date"], query["DateTo"], query["Type"], query["LiveShow"]),
                         ("2026-12-01", "2026-12-01", "3", "1"))

    def test_writes_only_yesterday_and_preserves_60_days_with_bdx_mapping(self):
        items = [ITEM, {**ITEM, "Name": "示例同住人"}]
        rows = report.transform(items, DAY, SNAPSHOT, "demo", "示例酒店")
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [("大床房", "unified")]
        report.sync_guest_details(rows, "demo", SNAPSHOT, report.SOURCE, "pms_bdx", connection)
        self.assertEqual(cursor.execute.call_args_list[0].args[1], ("demo", "pms_bdx"))
        self.assertEqual(cursor.execute.call_args_list[1].args[1], ("demo", report.SOURCE, DAY))
        self.assertEqual(cursor.execute.call_args_list[-1].args[1], ("demo", report.SOURCE, date(2026, 10, 3)))
        written = cursor.executemany.call_args.args[1]
        self.assertEqual([row["room_type_id"] for row in written], ["unified", "unified"])
        connection.commit.assert_called_once()

    def test_dry_run_and_failed_query_never_write(self):
        with (patch.object(report, "now_shanghai", return_value=SNAPSHOT),
              patch.object(report, "collect", side_effect=[[], ValueError("查询失败")]),
              patch.object(report, "sync_guest_details") as sync):
            self.assertEqual(report.main(["--dry-run"]), 0)
            self.assertEqual(report.main([]), 1)
        sync.assert_not_called()
