from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from OTA采集服务 import collection_schema
from xuanzhu_pms import xuanzhu_rs01 as rs01


STAMP = datetime(2026, 12, 13, 11)
FIRST = date(2026, 12, 11)
LAST = date(2026, 12, 12)
ROOM = {"checkTransId": "stay", "roomNo": "0101"}
FEE = {**ROOM, "reportDate": str(FIRST), "payId": 1, "feeType": "全天房费",
       "orderAmount": "150.50", "payAmount": "120.50", "otaOrderNo": "OTA1"}
SALE = {**ROOM, "reportDate": str(FIRST), "rentNum": "0.5", "realPrice": "150.50",
        "baseNormalPrice": "180", "checkinTime": "2026-12-11 16:30:00"}


class XuanzhuRS01Tests(unittest.TestCase):
    def test_cashier_matches_only_missing_stays(self):
        stays = {(LAST, "stay"): [{}], (LAST, "other"): [{}, {}], (LAST, "unknown"): [{}]}
        fallback = MagicMock(return_value={"other": {STAMP}})
        rs01.enrich_stays({"list": [SALE]}, [FIRST, LAST], stays, fallback=fallback)
        fallback.assert_called_once_with({"other", "unknown"})
        self.assertEqual(stays[LAST, "stay"][0]["checkin_time"], datetime.fromisoformat(SALE["checkinTime"]))
        self.assertEqual([r["checkin_time"] for r in stays[LAST, "other"]], [STAMP, STAMP])
        self.assertIsNone(stays[LAST, "unknown"][0]["checkin_time"])

    def test_cashier_reads_inhouse_then_checked_out(self):
        row = {"入住时间": "2026-12-11 10:00:00", "退房时间": "2026-12-12 11:00:00"}
        with patch.object(rs01, "cashier_session") as session, patch.object(rs01, "request"), \
                patch.object(rs01, "cashier_page", side_effect=[
                    (1, [("A", row)]), (2, [("B", row), ("C", row)])]):
            session.return_value.__enter__.return_value = (None, None, None)
            times = rs01.cashier_arrivals("", "", {"A", "B"}, FIRST)
        self.assertEqual(times, {"A": {datetime(2026, 12, 11, 10)}, "B": {datetime(2026, 12, 11, 10)}})

    def test_pay_amount_and_stay_nights_are_independent(self):
        fees = {"list": [
            FEE,
            {**FEE, "roomNo": "0102", "payId": 2, "feeType": "冲减房费", "payAmount": "-20.50", "otaOrderNo": None},
            {**FEE, "reportDate": str(LAST), "payId": 3, "payAmount": "90"},
        ], "total": {"totalPayAmount": 190}}
        daily = {FIRST: {"room_revenue": 100}, LAST: {"room_revenue": 90}}
        rows, stays = rs01.fee_rows(fees, daily, [FIRST, LAST], "test", "测试酒店", STAMP)
        sales = {"list": [SALE, {**SALE, "roomNo": "0102"}, {**SALE, "reportDate": str(LAST), "rentNum": 1}]}
        self.assertEqual(rs01.enrich_stays(sales, [FIRST, LAST], stays), 0)
        self.assertEqual([r["room_fee"] for r in rows], [Decimal("120.50"), Decimal("-20.50"), Decimal("90")])
        self.assertEqual([r["room_nights"] for r in rows], [Decimal("0.5"), 0, Decimal("1")])
        self.assertEqual((rows[0]["checkin_time"], rows[0]["room_daily_price"], rows[0]["rack_rate"]),
                         (datetime(2026, 12, 11, 16, 30), Decimal("150.50"), Decimal(180)))
        self.assertEqual((rows[1]["source_payment_id"], rows[1]["order_id"]), ("2", ""))
        self.assertEqual(rows[1]["checkin_time"], rows[0]["checkin_time"])
        self.assertIsNone(rows[1].get("room_daily_price"))

    def test_arrival_crosses_days_without_copying_nights(self):
        other_day = {"room_no": "0102", "room_nights": None}
        unrelated = {"room_no": "0101", "room_nights": None}
        stays = {(LAST, "stay"): [other_day], (LAST, "other"): [unrelated]}
        unresolved = rs01.enrich_stays({"list": [SALE]}, [LAST], stays, sales_dates=[FIRST, LAST])
        self.assertEqual(unresolved, 0)
        self.assertEqual(other_day["checkin_time"], datetime(2026, 12, 11, 16, 30))
        self.assertIsNone(other_day["room_nights"])
        self.assertIsNone(unrelated["checkin_time"])

    def test_conflicting_arrivals_do_not_change_night_assignment(self):
        fees = {"list": [FEE], "total": {"totalPayAmount": "120.50"}}
        rows, stays = rs01.fee_rows(fees, {FIRST: {"room_revenue": Decimal("120.50")}},
                                    [FIRST], "test", "测试酒店", STAMP)
        conflicting = {**SALE, "reportDate": str(LAST), "checkinTime": "2026-12-12 10:00:00"}
        rs01.enrich_stays({"list": [SALE, conflicting]}, [FIRST, LAST], stays)
        self.assertIsNone(rows[0]["checkin_time"])
        self.assertEqual(rows[0]["room_nights"], Decimal("0.5"))

    def test_grand_total_matching_is_not_enough(self):
        fees = {"list": [FEE, {**FEE, "reportDate": str(LAST), "payId": 2, "payAmount": "79.50"}],
                "total": {"totalPayAmount": 200}}
        daily = {FIRST: {"room_revenue": 100}, LAST: {"room_revenue": 100}}
        with self.assertRaisesRegex(ValueError, "2026-12-11 房费与 JY01 不符"):
            rs01.fee_rows(fees, daily, [FIRST, LAST], "test", "测试酒店", STAMP)

    def test_ambiguous_or_unmatched_sales_leave_nights_empty(self):
        fees = {"list": [FEE], "total": {"totalPayAmount": "120.50"}}
        daily = {FIRST: {"room_revenue": Decimal("120.50")}}
        rows, stays = rs01.fee_rows(fees, daily, [FIRST], "test", "测试酒店", STAMP)
        for entries in ([SALE, {**SALE, "rentNum": 1}], [{**SALE, "roomNo": "0102"}]):
            self.assertEqual(rs01.enrich_stays({"list": entries}, [FIRST], stays), 1)
            self.assertIsNone(rows[0]["room_nights"])

    def test_rejects_duplicate_payments_and_missing_sales_days(self):
        fees = {"list": [FEE, FEE], "total": {"totalPayAmount": "241.00"}}
        with self.assertRaisesRegex(ValueError, "唯一键重复"):
            rs01.fee_rows(fees, {FIRST: {"room_revenue": 241}}, [FIRST], "test", "测试酒店", STAMP)
        with self.assertRaisesRegex(ValueError, "缺少有间夜的营业日"):
            rs01.enrich_stays({"list": [SALE]}, [FIRST, LAST], {}, expected_dates=[FIRST, LAST])

    def test_schema_uses_existing_rs01_table(self):
        specs = [("xuanzhu", Path(rs01.__file__), [])]
        self.assertEqual(collection_schema.required_tables("pms_fetch", specs),
                         {"hotel_room_type_mapping", "rs01_room_revenue_daily"})
