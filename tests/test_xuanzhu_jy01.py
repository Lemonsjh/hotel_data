import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from OTA采集服务 import collection_schema
from xuanzhu_pms import xuanzhu_jy01 as daily


DAY = "2026-12-10"
ROW = {
    "reportDate": DAY, "totalRooms": 61.0, "totalRents": 21.5,
    "totalRoomFee": 3369.31, "totalRoomConsumeFee": 3450,
    "rentPerTotal": "34.43%", "rentPer": "35%", "avgFee": 160.44, "revPar": 55.23, "revParA": 56.16,
}


def report(*rows, **overrides):
    return {"begin": DAY, "end": DAY, "maxDate": DAY, "list": list(rows), **overrides}


class XuanzhuJY01Tests(unittest.TestCase):
    day = date(2026, 12, 10)

    def test_reads_native_totals_and_total_rooms_denominator(self):
        metrics = daily.report_rows(report(ROW), [self.day])[self.day]
        self.assertEqual(metrics, {
            "room_count": 61,
            "room_nights": Decimal("21.5"),
            "room_revenue": Decimal("3369.31"),
            "occupancy_rate": Decimal("34.43"),
            "adr": Decimal("160.44"),
            "revpar": Decimal("55.23"),
        })

    def test_missing_and_duplicate_dates_reject_the_batch(self):
        for payload in (report(), report({**ROW, "reportDate": "2026-12-09"}), report(ROW, ROW),
                        report(ROW, begin="2026-12-09"), report({**ROW, "avgFee": None})):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                daily.report_rows(payload, [self.day])

    def test_not_yet_settled_yesterday_is_skipped(self):
        self.assertIsNone(daily.report_rows(report(maxDate="2026-12-09"), [self.day]))

    def test_runner_only_requires_the_daily_table_and_standard_mapping(self):
        specs = [("xuanzhu", Path(daily.__file__), [])]
        self.assertEqual(collection_schema.required_tables("pms_fetch", specs),
                         {"hotel_room_type_mapping", "jy01_hotel_statistics_daily"})
