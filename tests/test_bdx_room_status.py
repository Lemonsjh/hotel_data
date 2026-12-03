import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from bdx_pms import collector
from bdx_pms.room_status import parse_room_remain


DAY = date(2026, 12, 2)
TYPES = """
<thead><tr><td>房类</td><td>总房数</td></tr></thead>
<tbody>
<tr><td>云趣 &amp; 特价房</td><td>3</td></tr>
<tr><td>精品双床</td><td>6</td></tr>
<tr><td>总计</td><td>9</td></tr>
<tr><td>出租率</td><td>-</td></tr>
<tr><td>平均房价</td><td>-</td></tr>
</tbody>
"""
DETAIL = """
<tbody>
<tr><td roomType="01" date="2026-12-02" remain="-1"><a>2</a>/1
<td roomType="01" date="2026-12-03"><a>1</a>/2</tr>
<tr><td roomType="02" date="2026-12-02" remain="-6"><a>6</a>/0
<td roomType="02" date="2026-12-03"><a>5</a>/1</tr>
<tr><td>8/1</td></tr>
<tr id="rentratio"><td>88.89%</td></tr>
<tr><td><a date="2026-12-02">78.20</a></td></tr>
</tbody>
"""


def payload(detail=DETAIL):
    return {"html": {"RoomType": TYPES, "Detail": detail}}


class BdxRoomStatusTests(unittest.TestCase):
    def test_pairs_inventory_rows_and_uses_displayed_counts(self):
        rows = parse_room_remain(payload(), DAY)
        self.assertEqual(rows, [
            {"pms_room_type_id": "01", "room_type_name": "云趣 & 特价房", "total_rooms": 3,
             "occupied_rooms": 2, "available_rooms": 1, "overbooking_rooms": None},
            {"pms_room_type_id": "02", "room_type_name": "精品双床", "total_rooms": 6,
             "occupied_rooms": 6, "available_rooms": 0, "overbooking_rooms": None},
        ])

    def test_rejects_missing_duplicate_or_shifted_detail(self):
        malformed = (
            DETAIL.replace('roomType="02"', 'roomType="01"'),
            DETAIL.replace('date="2026-12-03"', 'date="2026-12-02"'),
            DETAIL.replace('date="2026-12-02"', 'date="2026-12-01"'),
            DETAIL.replace('roomType="02"', 'other="02"'),
        )
        for detail in malformed:
            with self.subTest(detail=detail), self.assertRaises(ValueError):
                parse_room_remain(payload(detail), DAY)

    def test_collection_keeps_holds_out_of_occupied_rooms(self):
        occupied_without_holds = DETAIL.replace("<a>2</a>/1", "<a>1</a>/2")
        with (
            patch.object(collector, "authenticate", return_value="示例酒店"),
            patch.object(collector, "fetch_room_remain",
                         side_effect=[parse_room_remain(payload(), DAY), parse_room_remain(payload(occupied_without_holds), DAY)]) as fetch,
            patch.object(collector, "collect_room_revenue", return_value={"01": Decimal("90"), "02": Decimal("300")}),
        ):
            rows = collector.collect("demo", "0019", "operator", "secret", "示例酒店",
                                     clock=lambda: datetime(2026, 12, 2, 17, 49))
        self.assertEqual([call.kwargs["include_holds"] for call in fetch.call_args_list], [True, False])
        self.assertEqual((rows[0]["occupied_rooms"], rows[0]["available_rooms"]), (1, 1))
        self.assertEqual(rows[0]["snapshot_hour"], datetime(2026, 12, 2, 17))
        self.assertEqual((rows[0]["room_revenue"], rows[0]["adr"], rows[0]["revpar"]),
                         (Decimal("90"), Decimal("90"), Decimal("30")))
