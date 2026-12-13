from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from OTA采集服务 import collection_schema
from xuanzhu_pms import xuanzhu_jl01 as jl01


SNAPSHOT = datetime(2026, 12, 11, 9)
YESTERDAY = date(2026, 12, 10)
ROOM = {
    "roomTypeId": 101.0, "roomTypeName": "家庭房", "num": 2.5,
    "dataRoomAmount": 250, "dataRoomConsume": 300,
    "rentPercentTotalRoom": 50, "rentPercent": 62.5,
    "average": 100, "revPar": 50, "revParForTotalRoom": 62.5,
}
TOTAL = {"roomTypeName": "合计", "num": 2.5, "dataRoomAmount": 250}


class XuanzhuJL01Tests(unittest.TestCase):
    def test_native_fields_and_no_summary_row(self):
        [row] = jl01.transform([ROOM, TOTAL], YESTERDAY, "test", "测试酒店", SNAPSHOT)
        self.assertEqual((row["pms_rate_room_type_id"], row["room_nights"], row["room_revenue"],
                          row["occupancy_rate"], row["adr"], row["revpar"]),
                         ("101", Decimal("2.5"), 250, 50, 100, 50))

    def test_missing_or_inconsistent_summary_and_duplicate_rooms_are_rejected(self):
        for payload in ([ROOM], [ROOM, {**TOTAL, "num": 2}], [ROOM, ROOM, TOTAL]):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                jl01.transform(payload, YESTERDAY, "test", "测试酒店", SNAPSHOT)

    def test_checks_yesterday_against_jy01_and_allows_empty_prior_year(self):
        query = Mock()

        @contextmanager
        def session(*_args):
            yield "测试酒店", query

        with patch.object(jl01, "report_session", session), \
             patch.object(jl01, "now_shanghai", return_value=SNAPSHOT), \
             patch.object(jl01, "report_rows") as daily:
            query.side_effect = [{}, [ROOM, TOTAL], []]
            daily.return_value = {YESTERDAY: {"room_nights": Decimal("2.5"), "room_revenue": 250}}
            rows = jl01.collect("test", "101", "test-cookie", SNAPSHOT)
            self.assertEqual([row["business_date"] for row in rows], [YESTERDAY])
            self.assertEqual(query.call_args.args[1]["times"], ["2025-12-10", "2025-12-10"])

            query.side_effect = [{}, [ROOM, TOTAL]]
            daily.return_value[YESTERDAY]["room_revenue"] = 240
            with self.assertRaisesRegex(ValueError, "与 JY01 不符"):
                jl01.collect("test", "101", "test-cookie", SNAPSHOT)

    def test_schema_uses_existing_jl01_table(self):
        specs = [("xuanzhu", Path(jl01.__file__), [])]
        self.assertEqual(collection_schema.required_tables("pms_fetch", specs),
                         {"hotel_room_type_mapping", "jl01_room_type_performance_daily"})
