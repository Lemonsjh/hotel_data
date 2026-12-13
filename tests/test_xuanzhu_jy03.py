from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from OTA采集服务 import collection_schema
from xuanzhu_pms import xuanzhu_jy03 as jy03


SNAPSHOT = datetime(2026, 12, 11, 9)
METRICS = {"totalRooms": 610, "serviceRooms": 14, "totalRents": 190,
           "totalRoomFee": 27332.97, "rentPerTotal": "31.15%", "avgFee": 143.86, "revPar": 44.81}
CURRENT = {"maxDate": "2026-12-10", "list": [{"reportDate": "2026-12-01~2026-12-10", **METRICS}]}


class XuanzhuJY03Tests(unittest.TestCase):
    def test_month_start_anchors_both_windows_on_the_previous_business_month(self):
        today = date(2027, 1, 1)
        self.assertEqual(jy03.collection_cutoffs(today, False, anchor_on_yesterday=True), [
            date(2025, 10, 31), date(2025, 11, 30), date(2025, 12, 31),
            date(2026, 10, 31), date(2026, 11, 30), date(2026, 12, 31),
        ])
        self.assertEqual(jy03.collection_cutoffs(today, True, anchor_on_yesterday=True),
                         [date(2025, 12, 31), date(2026, 12, 31)])

    def test_clipped_comparison_does_not_use_the_full_month(self):
        query = Mock(side_effect=[CURRENT, {}])

        @contextmanager
        def session(*_args):
            yield "测试酒店", query

        with patch.object(jy03, "report_session", session), \
             patch.object(jy03, "daily_totals", return_value={**METRICS, "serviceRooms": 23}) as daily, \
             patch.object(jy03, "now_shanghai", return_value=SNAPSHOT):
            rows = jy03.collect("test", "101", "test-cookie", SNAPSHOT, initialized=True)
        self.assertEqual(query.call_args_list[0].args, (jy03.REPORT_PATH, {"year": 2026, "month": 12}))
        self.assertEqual(query.call_args_list[1].args,
                         (jy03.DAILY_PATH, {"begin": "2025-12-01", "end": "2025-12-10"}))
        daily.assert_called_once()
        self.assertEqual([row["period_month"] for row in rows], ["2025-12", "2026-12"])
        self.assertEqual([row["maintain_rooms"] for row in rows], [23, 14])
        self.assertEqual(rows[-1]["revpar"], Decimal("44.81"))

    def test_rejects_month_report_outside_expected_dates(self):
        with self.assertRaisesRegex(ValueError, "营业日范围"):
            jy03.month_totals(CURRENT, date(2026, 12, 1), date(2026, 12, 11))

    def test_schema_uses_existing_monthly_table(self):
        specs = [("xuanzhu", Path(jy03.__file__), [])]
        self.assertEqual(collection_schema.required_tables("pms_fetch", specs),
                         {"hotel_room_type_mapping", "jy03_hotel_statistics_month"})
