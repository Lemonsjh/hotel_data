import unittest
from datetime import datetime
from decimal import Decimal
from unittest.mock import Mock

from zhuzher_pms import collector as c
from tests.test_bdx_storage import RoomDatabase


def page(row, total=1, index=1):
    cells = "".join(f"<td>{row.get(i, '')}</td>" for i in range(19))
    return (f'<table id="datalist"><tbody><tr>{cells}</tr></tbody></table>'
            f'共计{total}条<input id="currentPage" value="{index}">')


class RoomTests(unittest.TestCase):
    def test_pages(self):
        get = Mock(side_effect=[page({9: "A"}, 2), page({9: "B"}, 2, 2)])
        self.assertEqual([r[9] for r in c.orders(get, "order", 1)], ["A", "B"])
        self.assertIn(("page", 2), get.call_args.args[1])
        with self.assertRaises(ValueError):
            list(c.orders(Mock(return_value=page({}, 2)), "order", 1))

    def test_empty_requires_explicit_notice(self):
        empty = '<table id="datalist"><tbody> </tbody></table>'
        self.assertEqual(list(c.orders(Mock(return_value=empty + "未查询到记录"), "book")), [])
        with self.assertRaises(ValueError):
            list(c.orders(Mock(return_value=empty), "book"))

    def capture(self, rent="180"):
        cells = "".join(f"<td>{v}</td>" for v in [1, 0, 2, 2, 1, 0, 0, 0, 0, 0, 3] + [0]*6)
        names = ["A", "总计："]
        data = {
            "houseType.html": 'name="houset.id" value="1" name="houset.oldname" value="A"',
            "roomStatusForm.html": "".join(f"<tr><td>{n}</td>{cells}</tr>" for n in names),
            "futureRoomData.html": 'name="datetime" value="2026-12-15" name="endtime" value = "2026-12-15"'
                                   + "".join(f"<tr><td>{n}</td><td>2 1 0 1</td></tr>" for n in names),
            "order": page({9: "A", 10: "120", 16: "2026-12-15 12:00", 17: "在住"}),
            "book": page({8: "A", 9: "<div>80<br>100</div>......", 14: "2", 16: "预订：2",
                          12: "2026-12-15 15:00<br>2026-12-15 16:00"}),
            "getExpTodayBusinessData.json": c.json.dumps({"resultObj": {"expHouseRent": rent, "expRoomNight": 2}})
        }

        def get(path, params=None):
            return data[dict(params)["type"] if path == "simpleGroupManage.html" else path]

        return c.collect(get, datetime(2026, 12, 15, 14, 37), "hotel", "test")

    def test_room_rates_and_same_hour_replacement(self):
        rows = self.capture()
        self.assertEqual(rows[0]["adr"], Decimal("90.00"))
        self.assertEqual(rows[0]["revpar"], Decimal("60.00"))
        db = RoomDatabase("pms_room_type_hourly_status", rows[0])
        self.addCleanup(db.db.close)
        for _ in range(2):
            c.sync_mysql(rows, rows, source=c.SOURCE, mapping_platform="pms_zhuzher", connection=db)
        for table in ("pms_room_type_forecast", "pms_room_type_hourly_status"):
            self.assertEqual(db.db.execute(f"SELECT count(*), sum(occupied_rooms) FROM {table}").fetchone(), (1, 2))

    def test_reject_revenue_mismatch(self):
        with self.assertRaisesRegex(ValueError, "房费"):
            self.capture("181")
