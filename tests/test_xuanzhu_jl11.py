from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from OTA采集服务 import collection_schema
from xuanzhu_pms import xuanzhu_jl11 as jl11


SNAPSHOT = datetime(2026, 12, 11, 10)
ROOM = {"roomTypeId": 101, "roomTypeName": "家庭房", "totalRoomNum": 180, "num": 29.5,
        "dataRoomAmount": 2360, "rentPercentTotalRoom": 16.39, "average": 80, "revPar": 13.11,
        "overnightNum": 25, "overnightRentTotalPercent": 13.89, "overnightRentPercent": 16}
TOTAL = {"roomTypeName": "合计", "totalRoomNum": 180, "num": 29.5, "dataRoomAmount": 2360}
DAILY = {"total": {"totalRooms": 180, "totalRents": 29.5, "totalRoomFee": 2360}}


class XuanzhuJL11Tests(unittest.TestCase):
    def test_reads_native_window_and_uses_total_room_denominator(self):
        [row] = jl11.transform([ROOM, TOTAL], "hotel", "测试酒店", SNAPSHOT)
        self.assertEqual((row["period_start"], row["period_end"]), (date(2026, 11, 11), date(2026, 12, 10)))
        self.assertEqual((row["room_count"], row["room_nights"], row["overnight_room_count"]), (180, Decimal("29.5"), 25))
        self.assertEqual(row["overnight_occupancy_rate"], Decimal("13.89"))
        self.assertEqual(row["revpar"], Decimal("13.11"))

    def test_rejects_inconsistent_room_totals(self):
        with self.assertRaisesRegex(ValueError, "报表合计不符"):
            jl11.transform([ROOM, {**TOTAL, "totalRoomNum": 130}], "hotel", "测试酒店", SNAPSHOT)

    def test_checks_all_30_days_and_compares_jy01_amount(self):
        query = Mock(side_effect=[DAILY, [ROOM, TOTAL], {"total": {**DAILY["total"], "totalRoomFee": 2000}}, [ROOM, TOTAL]])

        @contextmanager
        def session(*_args):
            yield "测试酒店", query

        with patch.object(jl11, "report_session", session), patch.object(jl11, "report_rows") as daily, \
             patch.object(jl11, "now_shanghai", return_value=SNAPSHOT):
            self.assertEqual(len(jl11.collect("hotel", "101", "test-cookie", SNAPSHOT)), 1)
            self.assertEqual(len(daily.call_args.args[1]), 30)
            self.assertEqual(query.call_args.args[1]["times"], ["2026-11-11", "2026-12-10"])
            with self.assertRaisesRegex(ValueError, "与同区间 JY01 不符"):
                jl11.collect("hotel", "101", "test-cookie", SNAPSHOT)

    def test_schema_uses_existing_jl11_table(self):
        specs = [("xuanzhu", Path(jl11.__file__), [])]
        self.assertEqual(collection_schema.required_tables("pms_fetch", specs),
                         {"hotel_room_type_mapping", "jl11_room_type_classification"})
