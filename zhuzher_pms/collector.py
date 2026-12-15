"""住哲云当日房态。只读取房型、房量、房价及业务日期。"""
import argparse
import json
import os
import re
import sys
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from html import unescape
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zhuzher_pms import manual_login
from rezen_pms.storage import sync_mysql

SOURCE = "PMS（住哲云）"
TZ = timezone(timedelta(hours=8))


def plain(cell):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", cell)).split())


def table_rows(page):
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.S | re.I):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S | re.I)
        if cells:
            yield cells


def room_types(page):
    pairs = re.findall(r'name="houset.id" value="(\d+)".*?name="houset.oldname" value="([^"]+)"', page, re.S)
    ids = {unescape(name).strip(): code for code, name in pairs}
    if not ids or len(ids) != len(pairs) or len(set(ids.values())) != len(ids):
        raise ValueError("住哲云房型编号或名称缺失、重复")
    return ids


def inventory(page, future=False):
    result = {}
    total = None
    for row in table_rows(page):
        if len(row) != (2 if future else 18):
            continue
        name = plain(row[0])
        if future:
            # 当日预计占用、预离。可售取房态表，已扣除预留。
            values = plain(row[1]).split()
            counts = int(values[0]), int(values[3])
        else:
            counts = tuple(int(plain(row[i])) for i in (11, 1, 2, 4, 5))
        if name == "总计：":
            total = counts
            break
        if name in result:
            raise ValueError("住哲云房态房型重复")
        result[name] = counts
    if not result or total != tuple(map(sum, zip(*result.values()))):
        raise ValueError("住哲云房态合计不符")
    return result


def orders(get, kind, size=50):
    # 两个列表用不同位置的重复参数筛选在住、有效预订。
    args = [""] * (10 if kind == "order" else 14)
    if kind == "order":
        args[0] = "1"
    else:
        args[3], args[8] = "1", "0"
    yield from order_pages(get, kind, args, size)


def order_pages(get, kind, args, size=50):
    total = None
    page = 1
    while True:
        params = [("type", kind), ("pageSize", size), ("page", page)]
        text = get("simpleGroupManage.html", params + [("paraStrin", v) for v in args])
        count = re.search(r"共计\s*(\d+)条", text)
        current = re.search(r'id="currentPage" value="(\d+)"', text)
        body = re.search(r'id="datalist".*?<tbody[^>]*>(.*?)</tbody>', text, re.S)
        if page == 1 and body and not body[1].strip() and not count and "未查询到记录" in text:
            return
        if not body or not count or not current or int(current[1]) != page:
            raise ValueError(f"住哲云 {kind} 第 {page} 页分页信息不完整")
        if total is None:
            total = int(count[1])
        rows = list(table_rows(body[1]))
        if int(count[1]) != total or len(rows) != min(size, total - (page - 1) * size):
            raise ValueError(f"住哲云 {kind} 订单数量变化")
        for row in rows:
            if len(row) != 19:
                raise ValueError(f"住哲云 {kind} 订单列数异常")
            yield row
        if page * size >= total:
            return
        page += 1


def parts(cell):
    # 多房订单的折叠提示在首个 div 外，不参与计价。
    return [plain(v) for v in re.split(r"<br\s*/?>", cell.split("</div>")[0], flags=re.I) if plain(v)]


def prices(get, day):
    result = defaultdict(list)
    for row in orders(get, "order"):
        if plain(row[17]) != "在住":
            raise ValueError("住哲云在住筛选失效")
        if datetime.fromisoformat(plain(row[16])).date() > day:
            result[plain(row[9])].append(Decimal(plain(row[10])))
    for row in orders(get, "book"):
        qty = int(plain(row[14]))
        if not plain(row[16]).startswith("预订"):
            raise ValueError("住哲云预订筛选失效")
        names, rates, arrivals = map(parts, (row[8], row[9], row[12]))
        if len(names) == 1:
            names *= qty
        if not len(names) == len(rates) == len(arrivals) == qty:
            raise ValueError("住哲云预订房型、价格或到店时间与房数不一致")
        for name, rate, arrival in zip(names, rates, arrivals):
            if datetime.fromisoformat(arrival).date() == day:
                result[name].append(Decimal(rate))
    return result


def average(amount, rooms):
    return (amount / rooms).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if rooms else None


def collect(get, stamp, hotel_id, hotel_name):
    day = stamp.date()
    ids = room_types(get("houseType.html"))
    status = inventory(get("roomStatusForm.html"))
    params = dict(datetime=day.isoformat(), endtime=day.isoformat())
    future = get("futureRoomData.html", params)
    for key, value in params.items():
        if not re.search(rf'name="{key}"\s+value\s*=\s*"{value}"', future):
            raise ValueError("住哲云预测日期不符")
    forecast = inventory(future, True)
    rates = prices(get, day)
    if status.keys() != forecast.keys() or not status.keys() <= ids.keys() or not rates.keys() <= status.keys():
        raise ValueError("住哲云房型列表不一致")
    rows = []
    for name, (total, available, excess, booked, inhouse) in status.items():
        sold, departing = forecast[name]
        if sold != inhouse - departing + booked or sold != len(rates[name]):
            raise ValueError(f"住哲云 {name} 预计占用与订单间数不符")
        revenue = sum(rates[name], Decimal(0))
        rows.append(dict(hotel_id=hotel_id, hotel_name=hotel_name, source_platform=SOURCE,
                         snapshot_time=stamp, snapshot_hour=stamp.replace(minute=0, second=0, microsecond=0),
                         stay_date=day, room_type_name=name, pms_room_type_id=ids[name],
                         total_rooms=total, available_rooms=available, occupied_rooms=sold,
                         overbooking_rooms=excess, room_revenue=revenue,
                         adr=average(revenue, sold), revpar=average(revenue, total)))
    expected = json.loads(get("getExpTodayBusinessData.json"), parse_float=Decimal)["resultObj"]
    if (sum(r["occupied_rooms"] for r in rows) != Decimal(expected["expRoomNight"])
            or sum(r["room_revenue"] for r in rows) != Decimal(expected["expHouseRent"])):
        raise ValueError("住哲云预计间夜或房费与全店汇总不符")
    return rows


@contextmanager
def front_desk():
    cookie = os.environ.get("ZHUZHER_COOKIE")
    if not cookie:
        raise ValueError("请先登录住哲云")
    hotel = manual_login.hotel_identity(cookie)
    if hotel["hotel_code"] != os.environ.get("ZHUZHER_HOTEL_CODE"):
        raise ValueError("住哲云登录门店与配置编号不一致")
    with requests.Session() as session:
        session.headers.update({"Cookie": cookie, "Referer": manual_login.HOME_URL})

        def get(path, params=None):
            response = session.get(manual_login.LOGIN_URL + path, params=params, timeout=15, allow_redirects=False)
            if response.status_code != 200:
                raise RuntimeError(f"住哲云 {path} 查询失败（HTTP {response.status_code}）")
            return response.content.decode("utf-8")

        stamp = datetime.now(TZ).replace(tzinfo=None, microsecond=0)
        yield get, stamp, os.environ.get("HOTEL_ID"), hotel["hotel_name"]
        if datetime.now(TZ).date() != stamp.date() or manual_login.hotel_identity(cookie) != hotel:
            raise ValueError("住哲云采集期间日期或门店发生变化")


def fetch():
    with front_desk() as args:
        return collect(*args)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    rows = fetch()
    if not args.dry_run:
        sync_mysql(rows, rows, source=SOURCE, mapping_platform="pms_zhuzher")
    print("住哲云房态", len(rows), "个房型", {key: str(sum(r[key] for r in rows)) for key in
          ("total_rooms", "available_rooms", "occupied_rooms", "room_revenue")})
