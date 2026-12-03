import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import Mock, patch

from bdx_pms import revenue
from bdx_pms.revenue_reports import NightRent, RentalForecast


class BdxRevenueTests(unittest.TestCase):
    def test_occupied_rooms_use_jqgrid_pagination_parameters(self):
        today = date(2026, 12, 2)
        first = [{"RoomNo": str(number)} for number in range(1, 101)]
        last = [{"RoomNo": "101"}]
        responses = [
            {"pageNow": 1, "pageCount": 2, "total": 101, "data": first},
            {"pageNow": 2, "pageCount": 2, "total": 101, "data": last},
        ]
        session = Mock()
        with patch.object(revenue, "request_json", side_effect=responses) as request:
            self.assertEqual(revenue.fetch_occupied(session, today), first + last)
        for index, call in enumerate(request.call_args_list, start=1):
            self.assertEqual(call.args, (session, "GET", "/Book/GetOccupyRooms"))
            params = call.kwargs["params"]
            self.assertEqual(params["date"], today.isoformat())
            self.assertEqual(params["PageIndex"], index)
            self.assertEqual(params["PageSize"], 100)
            self.assertNotIn("page", params)
            self.assertNotIn("rows", params)

    def test_occupied_rooms_accept_explicit_empty_result(self):
        response = {"pageNow": 1, "pageCount": 0, "total": 0, "data": []}
        with patch.object(revenue, "request_json", return_value=response) as request:
            self.assertEqual(revenue.fetch_occupied(Mock(), date(2026, 12, 2)), [])
        request.assert_called_once()

    def test_occupied_rooms_reject_wrong_page_or_changed_total(self):
        first = {"pageNow": 1, "pageCount": 2, "total": 101, "data": [{"RoomNo": str(i)} for i in range(1, 101)]}
        second = {"pageNow": 2, "pageCount": 2, "total": 101, "data": [{"RoomNo": "101"}]}
        for field, value in (("pageNow", 1), ("total", 102)):
            with (
                self.subTest(field=field),
                patch.object(revenue, "request_json", side_effect=[first, {**second, field: value}]),
                self.assertRaisesRegex(ValueError, "占用房分页"),
            ):
                revenue.fetch_occupied(Mock(), date(2026, 12, 2))

    def test_in_house_and_pending_rates_must_reconcile_with_hotel_forecast(self):
        today = date(2026, 12, 2)
        rooms = [
            {"pms_room_type_id": "01", "room_type_name": "标准房", "occupied_rooms": 1},
            {"pms_room_type_id": "02", "room_type_name": "双床房", "occupied_rooms": 1},
            {"pms_room_type_id": "03", "room_type_name": "大床房", "occupied_rooms": 0},
        ]
        occupied = [
            {"RoomType": "01", "Status": 1, "RoomCount": 1, "RoomNo": "101"},
            {"RoomType": "02", "Status": 0, "RoomCount": 1, "BookID": "example"},
        ]
        pending = [
            {"RoomType": "02", "Status": 0, "CheckInDate": "2026-12-02", "CheckOutDate": "2026-12-03", "Price": 120},
            {"RoomType": "02", "Status": 0, "CheckInDate": "2026-12-03", "CheckOutDate": "2026-12-04", "Price": 130},
        ]
        house_rates = [NightRent("101", "标准房", Decimal("85.40"), date(2026, 12, 3))]
        with (
            patch.object(revenue, "fetch_occupied", return_value=occupied),
            patch.object(revenue, "request_json", return_value=pending),
            patch.object(revenue, "fetch_rent_reports", return_value=(house_rates, RentalForecast(Decimal("205.40"), 2, 0))) as reports,
        ):
            session = Mock()
            self.assertEqual(revenue.collect_room_revenue(session, today, rooms),
                             {"01": Decimal("85.40"), "02": Decimal("120"), "03": Decimal(0)})
            reports.return_value = house_rates, RentalForecast(Decimal("200"), 2, 0)
            with self.assertRaisesRegex(ValueError, "与全店预测不符"):
                revenue.collect_room_revenue(session, today, rooms)

    def test_uses_occupied_rooms_when_only_same_day_departures_explain_scope_difference(self):
        today = date(2026, 12, 3)
        rooms = [{"pms_room_type_id": "01", "room_type_name": "标准房", "occupied_rooms": 1}]
        occupied = [{"RoomType": "01", "Status": 1, "RoomCount": 1, "RoomNo": "101"}]
        staying = NightRent("101", "标准房", Decimal("80"), date(2026, 12, 4))
        leaving = NightRent("102", "标准房", Decimal("100"), today)
        forecast = RentalForecast(Decimal("130"), 1, 1)
        with (patch.object(revenue, "fetch_occupied", return_value=occupied),
              patch.object(revenue, "fetch_rent_reports", return_value=([staying, leaving], forecast)) as reports):
            self.assertEqual(revenue.collect_room_revenue(Mock(), today, rooms), {"01": Decimal("80")})
            for invalid in (forecast._replace(departing_rooms=0), forecast._replace(amount=Decimal("181")),
                            forecast._replace(occupied_rooms=2)):
                reports.return_value = [staying, leaving], invalid
                with self.assertRaisesRegex(ValueError, "与全店预测不符"):
                    revenue.collect_room_revenue(Mock(), today, rooms)
            for invalid in ([leaving], [staying, leaving._replace(checkout=staying.checkout)]):
                reports.return_value = invalid, forecast
                with self.assertRaisesRegex(ValueError, "与在住房号不一致"):
                    revenue.collect_room_revenue(Mock(), today, rooms)
