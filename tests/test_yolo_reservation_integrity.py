import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "yolo_pms"))
import yolo_jd01_data as jd01
import yolo_jd02_data as jd02
import yolo_rs01_data as rs01


SNAPSHOT = datetime(2026, 12, 4, 15)
BUSINESS_DAY = date(2026, 12, 3)
CONFIG = SimpleNamespace(hotel_id="test", hotel_name="test")
ORDER = {"order_id": "o1", "room_price": "88"}
GUEST = {"order_id": "o1", "guest_id": "g1", "business_date": "2026-12-03"}
PAYMENT = {
    "payment_id": "p1", "order_id": "o1", "trade_time": "2026-12-03 10:00:00",
    "charge_subject": "房费", "room_fee": "88", "daily_price": "88",
}
RECON = {"business_date": "2026-12-03", "room_nights": "1", "room_revenue": "88"}


class YoloReservationIntegrityTests(unittest.TestCase):
    def test_jd01_invalid_price_does_not_replace_orders(self):
        records = [{**ORDER, "room_price": "NaN"}, ORDER]
        with (
            patch.object(jd01, "query", return_value=records),
            patch.object(jd01, "sync_rows") as writer,
            patch.object(jd01, "save_output") as output,
        ):
            summary = jd01.collect(CONFIG, SNAPSHOT)
        self.assertTrue(summary["incomplete"])
        self.assertEqual((summary["row_count"], summary["written"]), (1, 0))
        output.assert_called_once()
        writer.assert_not_called()

    def test_jd02_all_invalid_is_incomplete(self):
        with (
            patch.object(jd02, "query", return_value=[{**GUEST, "guest_id": ""}]),
            patch.object(jd02, "sync_rows") as writer,
            patch.object(jd02, "save_output") as output,
        ):
            summary = jd02.collect(CONFIG, SNAPSHOT)
        self.assertTrue(summary["incomplete"])
        self.assertEqual((summary["row_count"], summary["written"]), (0, 0))
        output.assert_called_once()
        writer.assert_not_called()

    def test_jd01_jd02_true_empty_is_not_incomplete(self):
        for module in (jd01, jd02):
            with (
                self.subTest(report=module.TABLE),
                patch.object(module, "query", return_value=[]),
                patch.object(module, "sync_rows") as writer,
                patch.object(module, "save_output"),
            ):
                summary = module.collect(CONFIG, SNAPSHOT)
            self.assertFalse(summary["incomplete"])
            writer.assert_not_called()

    def test_rs01_bad_copy_does_not_consume_payment_id(self):
        rows, stats = rs01.build_rows(
            [{**PAYMENT, "room_fee": "invalid"}, PAYMENT], CONFIG, SNAPSHOT, [BUSINESS_DAY],
        )
        self.assertEqual([row["source_payment_id"] for row in rows], ["p1"])
        self.assertEqual(stats["issues"]["skipped_total"], 1)

    def test_rs01_malformed_ledger_or_reconciliation_blocks_snapshot(self):
        for ledger, recon in (
            ([PAYMENT, {**PAYMENT, "payment_id": "p2", "room_fee": "invalid"}], [RECON]),
            ([PAYMENT], [{**RECON, "room_revenue": ""}]),
        ):
            with (
                self.subTest(ledger=ledger, reconciliation=recon),
                patch.object(rs01, "report_window", return_value=[BUSINESS_DAY]),
                patch.object(rs01, "query", side_effect=[ledger, recon]),
                patch.object(rs01, "replace_snapshot") as writer,
                patch.object(rs01, "save_output") as output,
            ):
                summary = rs01.collect(CONFIG, SNAPSHOT)
            self.assertTrue(summary["incomplete"])
            self.assertEqual((summary["row_count"], summary["written"]), (1, 0))
            output.assert_called_once()
            writer.assert_not_called()

    def test_rs01_zero_placeholders_and_valid_reconciliation_difference(self):
        ledger = [PAYMENT, {**PAYMENT, "payment_id": "placeholder", "room_fee": "0"}]
        with (
            patch.object(rs01, "report_window", return_value=[BUSINESS_DAY]),
            patch.object(rs01, "query", side_effect=[ledger, [{**RECON, "room_revenue": "100"}]]),
            patch.object(rs01, "replace_snapshot", return_value=1) as writer,
            patch.object(rs01, "save_output"),
        ):
            summary = rs01.collect(CONFIG, SNAPSHOT)
        self.assertFalse(summary["incomplete"])
        self.assertEqual((summary["zero_amount_skipped"], summary["written"]), (1, 1))
        writer.assert_called_once()
