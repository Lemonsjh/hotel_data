import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from OTA采集服务 import collection_schema
from xuanzhu_pms import xuanzhu_room_status as room


class XuanzhuRoomStatusTests(unittest.TestCase):
    snapshot = datetime(2026, 12, 11, 15, 30)
    day = '2026-12-11'

    def payload(self):
        return {'retcode': 0, 'retdata': {
            'today': self.day, 'startDay': self.day, 'totalRoomNum': 4,
            'resourceList': [{'id': 101, 'roomTypeName': '双床房', 'roomNum': 4},
                             {'id': 'PQMD88', 'roomTypeName': '预期房费收入'}],
            'contentList': [{'resourceId': '101', 'start': self.day, 'end': self.day,
                             'titleAdmin1': '2', 'titleAdmin2': '2', 'titleAdmin3': 0,
                             'titleAdmin7': '245.36', 'titleAdmin8': '122.68',
                             'titleAdmin9': '122.68', 'titleAdmin10': '61.34'},
                            {'resourceId': 'PQMD88', 'title': '245.36'}],
        }}

    def test_uses_native_fields_and_skips_summary_rows(self):
        rows = room.transform(self.payload(), self.snapshot, 'test', '测试酒店')
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row['pms_room_type_id'], '101')
        self.assertEqual((row['total_rooms'], row['available_rooms'], row['occupied_rooms']), (4, 2, 2))
        self.assertEqual((row['room_revenue'], row['adr'], row['revpar']),
                         (Decimal('245.36'), Decimal('122.68'), Decimal('61.34')))
        self.assertEqual(row['snapshot_hour'], self.snapshot.replace(minute=0))
        self.assertIsNone(row['overbooking_rooms'])

    def zero_payload(self):
        payload = self.payload()
        events = payload['retdata']['contentList']
        events[0] = dict(resourceId='101', start=self.day, end=self.day, titleAdmin1='3',
                         titleAdmin2='0', titleAdmin5=1)
        events[1:] = [dict(resourceId=key, start=self.day, end=self.day, title=value)
                      for key, value in [('PQMD88', '0.0'), ('AQMD88', '0'), ('RZQMD88', '0.00')]]
        return payload

    def test_zero_occupancy_and_zero_totals_allow_omitted_prices(self):
        row, = room.transform(self.zero_payload(), self.snapshot, 'test', '测试酒店')
        self.assertEqual((row['total_rooms'], row['available_rooms'], row['occupied_rooms']), (4, 3, 0))
        self.assertEqual((row['room_revenue'], row['adr'], row['revpar']), (0, 0, 0))

    def test_missing_prices_require_unambiguous_same_day_zero_totals(self):
        for index, changes in [(0, {'titleAdmin2': '1'}), (0, {'titleAdmin2': None}),
                               (0, {'titleAdmin7': '0'}), (1, {'title': '80.0'}),
                               (2, {'start': '2026-12-10'}), (3, {'resourceId': 'RQMD88'})]:
            with self.subTest(changes=changes):
                payload = self.zero_payload()
                payload['retdata']['contentList'][index].update(changes)
                with self.assertRaises(ValueError):
                    room.transform(payload, self.snapshot, 'test', '测试酒店')

    def test_rejects_wrong_day_missing_financial_metric_and_incomplete_batch(self):
        for changes in ({'start': '2026-12-12'}, {'titleAdmin8': None}, {'resourceId': '102'}):
            with self.subTest(changes=changes):
                payload = self.payload()
                payload['retdata']['contentList'][0].update(changes)
                with self.assertRaises(ValueError):
                    room.transform(payload, self.snapshot, 'test', '测试酒店')

    def test_cashier_link_must_match_authenticated_shop(self):
        html = """<a class="navbar-brand"><span>测试酒店 [101]</span></a>
        <a onclick="toCashier('101','12', 'https')">进入收银台</a>
        <script>function toCashier(shopCode, shopId, https) {
        let param = {userCode: "operator"}; }
        function openWindowWithPost(url, params) {}</script>"""
        self.assertEqual(room.read_cashier_link(html, '101'), ('测试酒店', '12', 'operator'))
        with self.assertRaisesRegex(ValueError, '门店'):
            room.read_cashier_link(html, '102')

    def test_dispatch_writes_the_same_batch_to_both_existing_tables(self):
        spec = [('xuanzhu', Path(room.__file__), [])]
        self.assertEqual(collection_schema.required_tables('pms_fetch', spec),
                         {'pms_room_type_forecast', 'pms_room_type_hourly_status', 'hotel_room_type_mapping'})
        with patch.dict(room.os.environ, {'HOTEL_ID': 'test', 'XUANZHU_HOTEL_CODE': '101', 'XUANZHU_COOKIE': 'session=test'}), \
                patch.object(room, 'now_shanghai', return_value=self.snapshot), \
                patch.object(room, 'fetch_forecast', return_value=('测试酒店', self.payload())), \
                patch.object(room, 'sync_mysql') as write:
            self.assertEqual(room.main(['--dry-run']), 0)
            write.assert_not_called()
            self.assertEqual(room.main([]), 0)
        forecast, hourly = write.call_args.args
        self.assertEqual(forecast, hourly)
        self.assertEqual(write.call_args.kwargs, {'source': room.SOURCE, 'mapping_platform': 'pms_xuanzhu'})
