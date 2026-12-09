"""JL11 留空没有房日的比率，RS01 把同一科目加总后仍能对上房费。"""
from datetime import date, datetime, timedelta
from decimal import Decimal
import unittest
from unittest.mock import patch

from pms_dual.business import JL11_COLUMNS, RS01_COLUMNS, SOURCE, stamp_orders
from pms_dual.classification import merge_jl11, rezen_room_totals
from pms_dual.revenue import collect_meituan, collect_rezen
from pms_dual.store import PREVIOUS_MEITUAN, TABLES, create_statement, previous_meituan_rows, write_rs01
from rezen_pms.business import fetch_channel_order_ids
from rezen_pms.room_fee import assigned_nights, collapse_revenue, nights_by_room_type, revenue_lines


DAY = date(2026, 11, 10)
NEXT = date(2026, 11, 11)
STAMP = datetime(2026, 11, 11, 14, 0, 0)
START = date(2026, 10, 12)


def raw_line(**overrides):
    row = {
        "businessDate": "2026-11-10", "rmTypeDrpt": "溪眠", "rmTypeCd": "SSSC", "rmNum": "101",
        "acctNum": "9", "trnCd": "100", "trnDrpt1": "房费", "trnAmt": "100.00", "trnId": "T1",
        "guestName": "秘密客人", "checkoutTime": "2026-11-12 12:00:00", "arrivalTime": "2026-11-10 15:00:00",
        "roomRate": "260.00", "rateCd": "OTA", "operNm": "前台",
    }
    row.update(overrides)
    return row


def parsed(**overrides):
    row = raw_line(**overrides)
    return revenue_lines([row], DAY, DAY)[0]


def meituan_type(name, nights, fee, rooms="600", occ="10", overnight=None):
    return {
        "room_type_name": name, "snapshot_date": NEXT, "snapshot_time": STAMP,
        "period_start": START, "period_end": DAY, "section": "summary",
        "room_count": Decimal(rooms), "room_nights": Decimal(nights), "occupancy_rate": Decimal(occ),
        "room_revenue": Decimal(fee), "average_room_price": Decimal("100"), "revpar": Decimal("20"),
        "overnight_room_count": Decimal(overnight if overnight is not None else nights),
        "overnight_occupancy_rate": Decimal(occ),
    }


class RevenueLineTests(unittest.TestCase):
    def test_same_subject_is_summed_and_guest_fields_stay_out(self):
        lines = revenue_lines([
            raw_line(trnAmt="100.00", trnId="T1"),
            raw_line(trnAmt="50.00", trnId="T2"),
            raw_line(trnAmt="-20.00", trnCd="103", trnDrpt1="房费-调整", checkoutTime=None, trnId="T3"),
        ], DAY, DAY)
        self.assertTrue(all("guestName" not in line and "trnId" not in line for line in lines))
        self.assertEqual(sum(assigned_nights(lines, DAY).values(), Decimal(0)),
                         sum(nights_by_room_type(lines, DAY).values(), Decimal(0)))
        rows = collapse_revenue(lines, {"9": "001234"})
        by_subject = {row["charge_subject"]: row for row in rows}
        self.assertEqual(by_subject["房费"]["order_id"], "001234")
        self.assertEqual(by_subject["房费"]["source_payment_id"], "")
        self.assertEqual(by_subject["房费"]["room_fee"], Decimal("150.00"))
        self.assertEqual(by_subject["房费"]["room_nights"], Decimal(1))
        self.assertEqual(by_subject["房费"]["room_daily_price"], Decimal("260.00"))
        self.assertIsNone(by_subject["房费"]["rack_rate"])
        self.assertEqual(by_subject["房费-调整"]["room_fee"], Decimal("-20.00"))
        self.assertEqual(by_subject["房费-调整"]["room_nights"], Decimal(0))
        self.assertIsNone(by_subject["房费"]["guest_name"])
        self.assertNotIn("秘密客人", str(rows))
        self.assertNotIn("T1", str(rows))

    def test_same_positive_amount_on_one_room_is_one_night(self):
        lines = [
            parsed(acctNum="b", trnAmt="100.00", trnId="T1"),
            parsed(acctNum="a", rmNum="101", trnAmt="100.00", trnId="T2"),
        ]
        rows = {row["order_id"]: row for row in collapse_revenue(lines, {"a": "a", "b": "b"})}
        self.assertEqual(rows["a"]["room_nights"] + rows["b"]["room_nights"], Decimal(1))
        self.assertEqual(rows["a"]["room_fee"] + rows["b"]["room_fee"], Decimal("200.00"))

    def test_multiple_accounts_with_same_or_missing_channel_id_keep_their_fees(self):
        lines = [parsed(acctNum=account) for account in ("a", "b", "c", "d")]
        rows = stamp_orders(collapse_revenue(lines, {"c": "456", "d": "456"}),
                            "h1", "测试酒店", STAMP, RS01_COLUMNS, "pms_rezen")
        self.assertEqual([(row["order_id"], row["source_payment_id"]) for row in rows],
                         [("", "rz:a"), ("", "rz:b"), ("456", "rz:c"), ("456", "rz:d")])
        self.assertEqual(sum(row["room_fee"] for row in rows), Decimal("400.00"))

    def test_channel_lookup_uses_only_unique_ota_numbers(self):
        records = [
            {"acctNum": "a", "otaNum": "001234"}, {"acctNum": "a", "otaNum": " "},
            {"acctNum": "b", "otaNum": "456"}, {"acctNum": "b", "otaNum": "789"},
            {"acctNum": "c", "otaNum": "-"},
        ]
        with patch("rezen_pms.business._records", return_value=records) as fetch:
            self.assertEqual(fetch_channel_order_ids({"a", "b", "c", "d"}), {"a": "001234"})
        fetch.assert_called_once_with({"page": False, "acctNumList": ["a", "b", "c", "d"]})

    def test_blank_checkout_does_not_echo_the_guest(self):
        with self.assertRaisesRegex(ValueError, "离店日期") as caught:
            revenue_lines([raw_line(checkoutTime=None, guestName="秘密客人")], DAY, DAY)
        self.assertNotIn("秘密客人", str(caught.exception))


class ClassificationTests(unittest.TestCase):
    def test_shared_room_type_keeps_nights_and_fee_and_leaves_rates_empty(self):
        merged = merge_jl11(
            [meituan_type("溪眠", "60", "8000", rooms="600", occ="10"),
             meituan_type("电竞", "2", "400", rooms="220", occ="0.91")],
            {"溪眠": {"room_nights": Decimal(10), "room_revenue": Decimal("1000.00")},
             "山语": {"room_nights": Decimal(3), "room_revenue": Decimal("300.00")}},
            "h1", "测试酒店", STAMP, {})
        self.assertEqual([list(row) for row in merged], [list(JL11_COLUMNS)] * 3)
        by_name = {row["room_type_name"]: row for row in merged}
        self.assertEqual(by_name["溪眠"]["room_nights"], Decimal("70.0000"))
        self.assertEqual(by_name["溪眠"]["room_revenue"], Decimal("9000.00"))
        self.assertEqual(by_name["溪眠"]["average_room_price"], Decimal("128.5714"))
        self.assertIsNone(by_name["溪眠"]["room_count"])
        self.assertIsNone(by_name["溪眠"]["occupancy_rate"])
        self.assertIsNone(by_name["溪眠"]["revpar"])
        self.assertIsNone(by_name["溪眠"]["overnight_room_count"])
        self.assertIsNone(by_name["溪眠"]["overnight_occupancy_rate"])
        self.assertEqual(by_name["电竞"]["room_count"], Decimal("220"))
        self.assertEqual(by_name["电竞"]["occupancy_rate"], Decimal("0.91"))
        self.assertEqual(by_name["电竞"]["overnight_room_count"], Decimal("2"))
        self.assertEqual(by_name["山语"]["room_nights"], Decimal("3.0000"))
        self.assertIsNone(by_name["山语"]["room_count"])
        self.assertEqual(by_name["溪眠"]["source_platform"], "PMS（美团+Rezen）")

    def test_one_short_night_is_allowed_and_a_second_day_is_not(self):
        later = date(2026, 11, 12)
        line = {
            "business": DAY, "room_type_name": "溪眠", "room_type_code": "SSSC", "room": "101",
            "account": "a", "subject": "房费", "code": "100", "amount": Decimal("10.00"), "checkout": later,
        }
        daily = {DAY: {"nights": Decimal(2), "revenue": Decimal("10.00")}}
        totals = rezen_room_totals([line], daily)
        self.assertEqual(totals["溪眠"]["room_nights"], Decimal(1))
        other = {**line, "business": NEXT}
        with self.assertRaisesRegex(ValueError, "间夜"):
            rezen_room_totals([line, other], {**daily, NEXT: {"nights": Decimal(2), "revenue": Decimal("10.00")}})
        with self.assertRaisesRegex(ValueError, "房费"):
            rezen_room_totals([line], {DAY: {"nights": Decimal(1), "revenue": Decimal("9.00")}})

    def test_conflicting_unified_room_type_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "不同的统一房型"):
            merge_jl11([meituan_type("溪眠", "1", "10")],
                       {"溪眠": {"room_nights": Decimal(1), "room_revenue": Decimal("10.00")}},
                       "h1", "测试酒店", STAMP,
                       {("pms_meituan", "溪眠"): "U1", ("pms_rezen", "溪眠"): "U2"})

    def test_create_statements_do_not_alter_columns(self):
        for table, marker in (
            ("jl11_room_type_classification", "jl11_room_type_classification"),
            ("rs01_room_revenue_daily", "uk_room_fee_daily"),
        ):
            self.assertIn(table, TABLES)
            statement = create_statement(table)
            self.assertIn(f"CREATE TABLE IF NOT EXISTS `{table}`", statement)
            self.assertIn(marker, statement)
            self.assertNotIn("ALTER TABLE", statement)
        self.assertIn("charge_subject", RS01_COLUMNS)
        self.assertIn("source_payment_id", RS01_COLUMNS)
        self.assertNotIn("trn_id", RS01_COLUMNS)


def fee_row(stamp):
    row = {column: "" for column in RS01_COLUMNS}
    row.update({
        "hotel_id": "h1", "hotel_name": "测试酒店", "source_platform": SOURCE,
        "business_date": DAY, "order_id": "100", "room_no": "101", "charge_subject": "房费",
        "snapshot_time": stamp, "room_nights": Decimal("1"), "room_fee": Decimal("100.00"),
        "mapping_platform": "pms_meituan",
    })
    return row


class Cursor:
    def __init__(self, existing):
        self.existing = existing
        self.statements = []
        self.last = ""

    def execute(self, sql, params=None):
        self.last = sql
        self.statements.append((sql, params))

    def executemany(self, sql, rows):
        self.statements.append((sql, rows))

    def fetchone(self):
        return ("source_payment_id",)

    def fetchall(self):
        if "snapshot_time FROM `rs01_room_revenue_daily`" in self.last:
            return self.existing
        return []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class Connection:
    def __init__(self, cursor):
        self.cursor_obj = cursor
        self.committed = 0
        self.rolled_back = False

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        self.committed += 1

    def rollback(self):
        self.rolled_back = True


class RevenueSwitchTests(unittest.TestCase):
    def test_rezen_routine_reads_only_yesterday(self):
        snapshot = datetime(2026, 12, 1, 8)
        yesterday = date(2026, 11, 30)
        daily = {yesterday: {"revenue": Decimal(0), "nights": Decimal(0)}}
        with patch("pms_dual.revenue.takeover_date", return_value=None), \
             patch("rezen_pms.business.fetch_daily", return_value=daily) as fetch_daily, \
             patch("rezen_pms.business.fetch_months") as fetch_months, \
             patch("rezen_pms.business.fetch_room_fee_lines", return_value=[]) as fetch_fees:
            self.assertEqual(collect_rezen(snapshot, initial=False), [])
        fetch_daily.assert_called_once_with(yesterday, yesterday)
        fetch_fees.assert_called_once_with(yesterday, yesterday)
        fetch_months.assert_not_called()

    def test_meituan_empty_detail_requires_zero_revenue_in_daily_report(self):
        with patch("pms_dual.revenue.takeover_date", return_value=None), \
             patch("pms_dual.revenue.collect_revenue", return_value=[]), \
             patch("pms_dual.revenue.collect_daily") as fetch_daily:
            fetch_daily.return_value = [{"room_count": 50, "room_revenue": Decimal(100)}]
            with self.assertRaisesRegex(ValueError, "房费与经营日报未对上"):
                collect_meituan("cookie", "h1", "测试酒店", "1", STAMP, initial=False)
            fetch_daily.return_value[0]["room_revenue"] = Decimal(0)
            self.assertEqual(collect_meituan("cookie", "h1", "测试酒店", "1", STAMP, initial=False), [])
        self.assertEqual(fetch_daily.call_args.kwargs["dates"], [DAY])

    def test_a_side_failure_does_not_write_and_the_next_attempt_can_succeed(self):
        from pms_dual.jobs import main_revenue

        with patch("pms_dual.jobs.hotel_context", return_value=("h1", "测试酒店")), \
             patch("pms_dual.jobs.needs_revenue_backfill", return_value=False), \
             patch("pms_dual.jobs.collect_revenue", return_value=[fee_row(STAMP)]) as meituan, \
             patch("pms_dual.jobs.collect_rezen_revenue", side_effect=[ValueError("对账失败"), []]), \
             patch("pms_dual.jobs.remember"), patch("pms_dual.jobs.write_rs01") as write:
            self.assertEqual(main_revenue([]), 1)
            write.assert_not_called()
            self.assertEqual(main_revenue([]), 0)
            write.assert_called_once()
        self.assertEqual(meituan.call_count, 2)

    def test_previous_meituan_is_the_only_source_that_can_be_replaced(self):
        self.assertTrue(previous_meituan_rows(
            [(PREVIOUS_MEITUAN, STAMP)], STAMP, other_message="其他", newer_message="更新"))
        self.assertFalse(previous_meituan_rows(
            [(SOURCE, STAMP)], STAMP, other_message="其他", newer_message="更新"))
        with self.assertRaisesRegex(ValueError, "其他"):
            previous_meituan_rows([("PMS（宝寓）", STAMP)], STAMP, other_message="其他", newer_message="更新")
        with self.assertRaisesRegex(ValueError, "更新"):
            previous_meituan_rows(
                [(PREVIOUS_MEITUAN, STAMP + timedelta(seconds=1))], STAMP,
                other_message="其他", newer_message="更新")
        with self.assertRaisesRegex(ValueError, "其他"):
            previous_meituan_rows(
                [(PREVIOUS_MEITUAN, STAMP), ("PMS（Foxhis）", STAMP)], STAMP,
                other_message="其他", newer_message="更新")

    def test_previous_meituan_revenue_in_the_window_is_replaced(self):
        cursor = Cursor([{"source_platform": PREVIOUS_MEITUAN, "snapshot_time": STAMP}])
        connection = Connection(cursor)
        with patch("pms_dual.store._cleanup"):
            write_rs01([fee_row(STAMP)], STAMP, initial=False, connection=connection)
        replaced = [
            params for sql, params in cursor.statements
            if sql.startswith("DELETE") and params and params[1] == PREVIOUS_MEITUAN
        ]
        self.assertEqual(replaced, [("h1", PREVIOUS_MEITUAN, DAY, DAY)])
        self.assertFalse(connection.rolled_back)
        self.assertGreaterEqual(connection.committed, 1)

    def test_rezen_blank_channel_orders_replace_the_collected_day(self):
        cursor = Cursor([{"source_platform": SOURCE, "snapshot_time": STAMP}])
        connection = Connection(cursor)
        row = fee_row(STAMP) | {"order_id": "", "source_payment_id": "rz:9", "mapping_platform": "pms_rezen"}
        with patch("pms_dual.store.ensure_table"), patch("pms_dual.store._cleanup"):
            write_rs01([row], STAMP, initial=False, connection=connection)
        deletes = [(sql, params) for sql, params in cursor.statements if sql.startswith("DELETE")]
        self.assertEqual(len(deletes), 1)
        self.assertIn("business_date IN", deletes[0][0])
        self.assertEqual(deletes[0][1], ("h1", SOURCE, DAY))
        self.assertEqual(connection.committed, 1)

    def test_revenue_cannot_replace_days_before_takeover(self):
        connection = Connection(Cursor([]))
        with patch.dict("os.environ", {"MEITUAN_PMS_TAKEOVER_DATE": NEXT.isoformat()}), \
             self.assertRaisesRegex(ValueError, "日期范围不一致"):
            write_rs01([fee_row(STAMP)], STAMP, initial=False, connection=connection)
        self.assertEqual(cursor_statements(connection), [])

    def test_daily_revenue_cannot_replace_an_earlier_business_day(self):
        connection = Connection(Cursor([]))
        earlier = fee_row(STAMP) | {"business_date": DAY - timedelta(days=1)}
        with self.assertRaisesRegex(ValueError, "日期范围不一致"):
            write_rs01([earlier], STAMP, initial=False, connection=connection)
        self.assertEqual(cursor_statements(connection), [])

    def test_another_pms_still_blocks_the_revenue_window(self):
        cursor = Cursor([{"source_platform": "PMS（宝寓）", "snapshot_time": STAMP}])
        connection = Connection(cursor)
        with patch("pms_dual.store._cleanup"), self.assertRaisesRegex(ValueError, "其他 PMS"):
            write_rs01([fee_row(STAMP)], STAMP, initial=False, connection=connection)
        self.assertFalse(any(sql.startswith("DELETE") for sql, _params in cursor.statements))
        self.assertTrue(connection.rolled_back)

    def test_a_newer_batch_still_blocks_the_revenue_window(self):
        cursor = Cursor([{"source_platform": SOURCE, "snapshot_time": STAMP + timedelta(seconds=1)}])
        connection = Connection(cursor)
        with patch("pms_dual.store._cleanup"), self.assertRaisesRegex(ValueError, "更新批次"):
            write_rs01([fee_row(STAMP)], STAMP, initial=False, connection=connection)
        self.assertTrue(connection.rolled_back)

    def test_empty_revenue_does_not_delete_history(self):
        connection = Connection(Cursor([]))
        write_rs01([], STAMP, initial=False, connection=connection)
        self.assertEqual(connection.committed, 0)
        self.assertEqual(cursor_statements(connection), [])


def cursor_statements(connection):
    return connection.cursor_obj.statements
