import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from bdx_pms import revenue_report as report
from bdx_pms.account_entries import parse_entries


SNAPSHOT = datetime(2026, 12, 2, 8)
DAY = date(2026, 12, 1)
CHECKED_IN = datetime(2026, 11, 30, 21)
STAY = {"room_no": "101", "room_type_name": "大床房", "guest_name": "示例客人", "customer_source": "散客",
        "checkin_time": CHECKED_IN, "room_daily_price": Decimal("120"), "room_nights": Decimal("0.50"),
        "charges": {"夜租": Decimal("120"), "房租调整": Decimal("-10")}}


class RoomRevenueReportTests(unittest.TestCase):
    def test_use_work_date_and_native_room_subject(self):
        pages = [[{0: "示例酒店"}, {0: "收银入帐明细表"},
                  {0: "类型：工作日期 日期：2026-12-01 至：2026-12-01 表类型：全责制"},
                  dict(enumerate(("项目名称", "账号", "房号", "姓名", "金额", "工作日期", "操作员"))),
                  dict(enumerate(("夜核房租", "00001", "101", "示例客人", "120.00", "2026/12/1", "夜审")))]]
        self.assertEqual(parse_entries(pages, DAY, "示例酒店"), {
            ("101", "示例客人", "夜租"): [("00001", Decimal("120.00"), "夜审")],
        })
        pages[0][-1][5] = "2026/12/2"
        with self.assertRaisesRegex(ValueError, "工作日期不符"):
            parse_entries(pages, DAY, "示例酒店")

    def test_signed_charges_and_room_nights_are_preserved_without_repeating_nights(self):
        ledger = {("101", "示例客人", "夜租"): [("00001", Decimal("120"), "夜审"),
                                             ("00002", Decimal("80"), "其他")],
                  ("101", "示例客人", "房租调整"): [("00001", Decimal("-10"), "甲"),
                                               ("00002", Decimal("-10"), "乙")]}
        checkout = datetime(2026, 12, 3, 14)
        rows = report.make_rows([{**STAY, "checkout_time": checkout}], ledger, "demo", "示例酒店", DAY, SNAPSHOT)
        self.assertEqual([row["checkout_time"] for row in rows], [checkout, checkout])
        self.assertEqual([(row["room_nights"], row["room_fee"], row["operator_name"]) for row in rows], [
            (Decimal("0.50"), Decimal("120"), "夜审"), (Decimal(0), Decimal("-10"), None),
        ])
        self.assertEqual(rows[0]["order_id"], "")
        self.assertEqual(rows[0]["source_payment_id"], "")

    def test_same_room_other_stay_is_not_merged_without_account(self):
        with self.assertRaisesRegex(ValueError, "无法区分"):
            report.make_rows([STAY, {**STAY, "guest_name": "另一住客"}], {}, "demo", "示例酒店", DAY, SNAPSHOT)

    def test_conflicting_checkout_times_keep_fees_without_guessing_time(self):
        stay = {**STAY, "checkin_no": "00001", "charges": {"夜租": Decimal("60")}}
        stays = [{**stay, "checkout_time": SNAPSHOT.replace(hour=h)} for h in (11, 14)]
        row, = report.make_rows(stays, {}, "demo", "示例酒店", DAY, SNAPSHOT)
        self.assertEqual(row["room_fee"], Decimal("120"))
        self.assertIsNone(row["checkout_time"])

    def test_distinct_native_checkin_numbers_preserve_both_zero_fee_stays(self):
        first = {**STAY, "charges": {}, "checkin_no": "00001"}
        second = {**first, "guest_name": "另一住客", "checkin_no": "00002"}
        rows = report.make_rows([first, second], {}, "demo", "示例酒店", DAY, SNAPSHOT)
        self.assertEqual([(row["order_id"], row["room_fee"], row["room_nights"]) for row in rows], [
            ("00001", Decimal(0), Decimal("0.50")), ("00002", Decimal(0), Decimal("0.50")),
        ])

    def test_initial_and_daily_windows_reconcile_every_day_including_zero_days(self):
        with (patch.object(report, "authenticate", return_value="示例酒店"),
              patch.object(report, "business_day", return_value=SNAPSHOT.date()),
              patch.object(report, "fetch_rent_detail", return_value=[]) as rent,
              patch.object(report, "fetch_account_entries") as ledger,
              patch.object(report, "check_room_revenue") as reconcile):
            kwargs = {"snapshot": SNAPSHOT, "clock": lambda: SNAPSHOT}
            for initialized, expected in ((False, 30), (True, 1)):
                rent.reset_mock()
                reconcile.reset_mock()
                rows = report.collect("demo", "19", "operator", "secret", "示例酒店", initialized=initialized, **kwargs)
                self.assertEqual(rows, [])
                self.assertEqual(rent.call_count, expected)
                self.assertEqual(reconcile.call_count, expected)
                self.assertEqual(rent.call_args.args[1], DAY)
                self.assertEqual(reconcile.call_args.args[2], Decimal(0))
            ledger.assert_not_called()

    def test_does_not_query_report_before_collection_time_or_night_audit(self):
        with (patch.object(report, "authenticate", return_value="示例酒店") as login,
              patch.object(report, "business_day", return_value=DAY),
              patch.object(report, "fetch_rent_detail") as rent):
            result = report.collect("demo", "19", "operator", "secret", "示例酒店", initialized=True,
                                    snapshot=SNAPSHOT.replace(hour=4))
            self.assertIsNone(result)
            login.assert_not_called()
            result = report.collect("demo", "19", "operator", "secret", "示例酒店", initialized=True, snapshot=SNAPSHOT)
            self.assertIsNone(result)
            rent.assert_not_called()
