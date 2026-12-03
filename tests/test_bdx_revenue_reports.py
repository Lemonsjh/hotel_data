import base64
import json
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import Mock

from bdx_pms.revenue_reports import NightRent, RentalForecast, fetch_rent_reports


NIGHT_HEADER = """
<tr><td colspan="4">客户</td><td colspan="2">房号</td><td colspan="2">房型</td>
<td colspan="2">房价</td><td>入住日</td><td>离店日</td></tr>
"""
NIGHT_ROW = """
<tr><td colspan="4"></td><td colspan="2">0008</td><td colspan="2">山景 &amp; 大床</td>
<td colspan="2">145.50</td><td>2026/12/1</td><td>2026/12/3</td></tr>
"""
FORECAST_HEADER = "<tr><td>日期</td><td colspan='2'>预计在住房数</td><td>预计房租</td><td>预离房数</td></tr>"


def response(*pages, pages_count=None):
    result = {"pagesCount": pages_count or len(pages),
              "pagesArray": [{"content": content} for content in pages] + ["auxiliary resource"]}
    return Mock(status_code=200, content=json.dumps(json.dumps(result)).encode("utf-8"))


def viewer_page():
    options = {"viewerId": "Viewer", "routes": {}, "formValues": {}, "clientGuid": "test-guid",
               "reportDesignerMode": False, "shortProductVersion": "test", "server": {
                   "cacheMode": "ObjectSession", "cacheTimeout": 10, "cacheItemPriority": "Default",
                   "useRelativeUrls": True, "passQueryParametersForResources": True, "passQueryParametersToReport": True,
               }}
    return Mock(status_code=200, text="new StiJsViewer({options:" + json.dumps(options) + "})", url="http://hotel.example")


class BeidouxingRevenueReportsTest(unittest.TestCase):
    def fetch(self, night_contents, forecast_contents):
        session = Mock()
        session.get.return_value = viewer_page()
        session.post.side_effect = [response(night_contents), response(forecast_contents)]
        return fetch_rent_reports(session, date(2026, 12, 2))

    def test_extracts_rate_and_matches_forecast_to_requested_day(self):
        night = NIGHT_HEADER + NIGHT_ROW + "<tr><td>总房价：</td><td>145.50</td></tr>"
        forecast = (FORECAST_HEADER + "<tr><td>2026/12/2</td><td colspan='2'>2</td><td>1,003.50</td><td>1</td></tr>"
                    "<tr><td>2026/12/3</td><td colspan='2'>0</td><td>0</td><td>0</td></tr>")
        rows, totals = self.fetch(night, forecast)
        self.assertEqual(rows, [NightRent("0008", "山景 & 大床", Decimal("145.50"), date(2026, 12, 3))])
        self.assertEqual(totals, RentalForecast(Decimal("1003.50"), 2, 1))

    def test_valid_zero_room_forecast_and_night_rent(self):
        night = NIGHT_HEADER + "<tr><td>总房价：</td><td>0</td></tr>"
        forecast = FORECAST_HEADER + "<tr><td>2026-12-02</td><td colspan='2'>0</td><td>0</td><td>0</td></tr>"
        self.assertEqual(self.fetch(night, forecast), ([], RentalForecast(Decimal("0"), 0, 0)))

    def test_refuses_unreconciled_night_rent_and_wrong_forecast_date(self):
        night = NIGHT_HEADER + NIGHT_ROW + "<tr><td>总房价：</td><td>150.50</td></tr>"
        current = FORECAST_HEADER + "<tr><td>2026-12-02</td><td colspan='2'>1</td><td>145.50</td><td>0</td></tr>"
        with self.assertRaisesRegex(ValueError, "总房价不一致"):
            self.fetch(night, current)
        with self.assertRaisesRegex(ValueError, "当天行缺失"):
            self.fetch(night, current.replace("2026-12-02", "2026-12-03"))

    def test_requests_continuous_viewer_and_reads_all_night_pages(self):
        session = Mock()
        session.get.return_value = viewer_page()
        first = NIGHT_HEADER + NIGHT_ROW
        second = NIGHT_HEADER + NIGHT_ROW.replace("0008", "0009") + "<tr><td>总房价：</td><td>291.00</td></tr>"
        forecast = FORECAST_HEADER + "<tr><td>2026-12-02</td><td colspan='2'>2</td><td>291.00</td><td>0</td></tr>"
        session.post.side_effect = [response(first, second), response(forecast)]

        rows, totals = fetch_rent_reports(session, date(2026, 12, 2))

        self.assertEqual([row[0] for row in rows], ["0008", "0009"])
        self.assertEqual(totals, RentalForecast(Decimal("291.00"), 2, 0))
        for get, post in zip(session.get.call_args_list, session.post.call_args_list, strict=True):
            self.assertEqual(get.kwargs["params"], post.kwargs["params"])
            form = post.kwargs["data"]
            self.assertEqual(form["stiweb_action"], "GetReport")
            self.assertEqual(json.loads(base64.b64decode(form["stiweb_parameters"]))["viewMode"], "Continuous")

        session.post.side_effect = [response(first, pages_count=2)]
        with self.assertRaisesRegex(ValueError, "30001 查询失败或页数不完整"):
            fetch_rent_reports(session, date(2026, 12, 2))
