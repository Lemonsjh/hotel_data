import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from bdx_pms import room_performance_report as report

SNAPSHOT = datetime(2026, 12, 2, 10)
YESTERDAY = date(2026, 12, 1)


class RoomPerformanceReportTests(unittest.TestCase):
    def test_report_uses_single_day_capacity_and_excludes_virtual_rooms(self):
        source = {
            "roomTypeData": [
                {"Code": "01", "Name": "示例房型", "RoomCount": 2, "RoomCharge": "133.06",
                 "allRoomTypeCount": 3, "allRoomCount": 3, "mRoomCount": 20},
                {"Code": "YFYF", "Name": "哑房型", "RoomCount": 0, "RoomCharge": 0,
                 "allRoomTypeCount": 0, "allRoomCount": 3},
            ],
            "customerData": [{"Code": "FI", "RoomCount": 2, "RoomCharge": "133.06", "allRoomCount": 3}],
        }
        row, = report.transform(source, YESTERDAY, "test", "示例酒店", SNAPSHOT)
        self.assertEqual((row["pms_rate_room_type_id"], row["room_nights"], row["room_revenue"]),
                         ("01", 2, Decimal("133.06")))
        self.assertEqual((row["occupancy_rate"], row["adr"], row["revpar"]),
                         (Decimal("66.6667"), Decimal("66.53"), Decimal("44.3533")))
        source["customerData"][0]["RoomCount"] = 3
        with self.assertRaisesRegex(ValueError, "客类合计不一致"):
            report.transform(source, YESTERDAY, "test", "示例酒店", SNAPSHOT)

    def test_report_waits_for_night_audit_without_querying_financials(self):
        with (patch.object(report, "authenticate", return_value="示例酒店"),
              patch.object(report, "business_day", return_value=YESTERDAY),
              patch.object(report, "request_json") as request):
            rows = report.collect("test", "demo", "operator", "secret", "示例酒店",
                                  snapshot=SNAPSHOT, clock=lambda: SNAPSHOT)
        self.assertIsNone(rows)
        request.assert_not_called()
