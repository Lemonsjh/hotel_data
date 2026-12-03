import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from bdx_pms import classification_report as report

SNAPSHOT = datetime(2026, 12, 2, 10)


class ClassificationReportTests(unittest.TestCase):
    def test_uses_period_room_days_and_preserves_fractional_nights(self):
        payload = {
            "roomTypeData": [
                {"Code": "01", "Name": "示例房型", "RoomCount": "81.50", "RoomCharge": "5618.50",
                 "allRoomTypeCount": 90, "allRoomCount": 90},
            ],
            "customerData": [{"Code": "FI", "RoomCount": "81.50", "RoomCharge": "5618.50", "allRoomCount": 90}],
        }
        with (patch.object(report, "authenticate", return_value="示例酒店"),
              patch.object(report, "business_day", return_value=SNAPSHOT.date()),
              patch.object(report, "request_json", return_value=payload) as request):
            row, = report.collect("test", "demo", "operator", "secret", "示例酒店",
                                  snapshot=SNAPSHOT, clock=lambda: SNAPSHOT)
        self.assertEqual(request.call_args.kwargs["params"],
                         {"beginDate": "2026-11-02", "endDate": "2026-12-01", "floorBuilding": ""})
        self.assertEqual((row["section"], row["period_start"], row["period_end"]),
                         ("summary", date(2026, 11, 2), date(2026, 12, 1)))
        self.assertEqual((row["room_count"], row["room_nights"], row["occupancy_rate"], row["revpar"]),
                         (Decimal(90), Decimal("81.50"), Decimal("90.5556"), Decimal("62.4278")))
        self.assertIsNone(row["overnight_room_count"])
        self.assertIsNone(row["overnight_occupancy_rate"])
