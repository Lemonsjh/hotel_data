"""按房型汇总北斗星当日预计房费，并与全店预测对账。"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import requests

from bdx_pms.revenue_reports import fetch_rent_reports
from OTA采集服务.bdx_login import BASE_URL


def request_json(session, method, path, **kwargs):
    try:
        response = session.request(method, BASE_URL + path, timeout=20, allow_redirects=False,
                                   headers={"X-Requested-With": "XMLHttpRequest"}, **kwargs)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError):
        raise ValueError("北斗星未返回有效的占用或预订明细") from None


def fetch_occupied(session, stay_date: date) -> list[dict]:
    params = {
        "date": stay_date.isoformat(), "q_RoomType": "", "inclucdeYuli": "False",
        "floorBuilding": "", "inclucdeRepair": "false", "inclucdeLock": "false", "PageSize": 100,
    }
    rows = []
    total = page_count = None
    page = 1
    while True:
        result = request_json(session, "GET", "/Book/GetOccupyRooms", params={**params, "PageIndex": page})
        if not isinstance(result, dict):
            raise ValueError(f"北斗星占用房分页响应不完整（第 {page} 页格式异常）")
        reported_page, reported_pages, reported_total = (result.get(key) for key in ("pageNow", "pageCount", "total"))
        items = result.get("data")
        if (any(type(value) is not int for value in (reported_page, reported_pages, reported_total))
                or not isinstance(items, list)):
            raise ValueError(f"北斗星占用房分页响应不完整（第 {page} 页缺少有效页码、总数或明细）")
        if page == 1:
            total, page_count = reported_total, reported_pages
        if (reported_page != page or reported_total != total or reported_pages != page_count
                or total < 0 or not 0 <= page_count <= max(1, total) or (total > 0 and page_count == 0)
                or len(rows) + len(items) > total or (page < page_count and not items)):
            raise ValueError(f"北斗星占用房分页响应不完整（请求第 {page} 页，返回 {reported_page}/{reported_pages} 页，"
                             f"声明 {reported_total} 条，本页 {len(items)} 条，已读取 {len(rows)} 条）")
        rows.extend(items)
        # 平台分页总数可能大于明细行数，读完声明的页数后由调用方逐房型核对占用房数。
        if page >= page_count:
            return rows
        page += 1


def room_fee(value) -> Decimal:
    try:
        fee = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("北斗星预订房价缺失或无效") from None
    if not fee.is_finite() or fee < 0:
        raise ValueError("北斗星预订房价缺失或无效")
    return fee


def collect_room_revenue(session, stay_date: date, rooms: list[dict]) -> dict[str, Decimal]:
    expected = {r["pms_room_type_id"]: r["occupied_rooms"] for r in rooms}
    names = {r["pms_room_type_id"]: " ".join(r["room_type_name"].split()) for r in rooms}
    occupied = fetch_occupied(session, stay_date)
    in_house, pending, counts = {}, defaultdict(Counter), Counter()
    for item in occupied:
        code, status, count = item.get("RoomType"), item.get("Status"), item.get("RoomCount")
        if code not in expected or status not in (0, 1) or type(count) is not int or count < 1:
            raise ValueError("北斗星占用房明细的房型、状态或房数无效")
        counts[code] += count
        if status == 1:
            room_no = str(item.get("RoomNo") or "").strip()
            if count != 1 or not room_no or room_no in in_house:
                raise ValueError("北斗星在住房号缺失或重复")
            in_house[room_no] = code
        else:
            book_id = item.get("BookID")
            if not book_id:
                raise ValueError("北斗星预抵明细缺少预订号")
            pending[book_id][code] += count
    if counts != Counter(expected):
        raise ValueError("北斗星占用房明细与房态预测的房数不一致")

    rates, forecast = fetch_rent_reports(session, stay_date)
    departing = [rate for rate in rates if rate.room_no not in in_house]
    missing = set(in_house) - {rate.room_no for rate in rates}
    if missing or any(rate.checkout != stay_date for rate in departing):
        raise ValueError(f"北斗星夜审前房租与在住房号不一致，缺少 {len(missing)} 间在住房或含非当日预离房")
    revenue = dict.fromkeys(expected, Decimal(0))
    for rent in rates:
        code = in_house.get(rent.room_no)
        if code is None:
            continue
        if rent.room_type != names[code]:
            raise ValueError("北斗星夜审前房租的房型与占用明细不一致")
        revenue[code] += rent.amount

    day = stay_date.isoformat()
    for book_id, book_counts in pending.items():
        details = request_json(session, "POST", "/BookDetail/GetBookRoomsLists",
                               params={"bookId": book_id, "status": 0}, json={})
        if not isinstance(details, list):
            raise ValueError("北斗星预订房价明细不完整")
        matched = Counter()
        for detail in details:
            check_in = str(detail.get("CheckInDate") or "")[:10]
            check_out = str(detail.get("CheckOutDate") or "")[:10]
            if detail.get("Status") != 0 or not check_in <= day < check_out:
                continue
            code = detail.get("RoomType")
            if code not in book_counts:
                raise ValueError("北斗星预订明细的房型与占用房不一致")
            matched[code] += 1
            revenue[code] += room_fee(detail.get("Price"))
        if matched != book_counts:
            raise ValueError("北斗星预抵房数与预订房价明细不一致")

    total = sum(revenue.values(), Decimal(0))
    difference = forecast.amount - total
    # 10042 的房租可能还含当日预离房。只有两边预离房数一致且差额在其房租内才采用占用范围的房费。
    departure_rent = sum((rent.amount for rent in departing), Decimal(0))
    if forecast.occupied_rooms != sum(counts.values()) or (difference and not (
        forecast.departing_rooms == len(departing) and 0 < difference <= departure_rent
    )):
        raise ValueError("北斗星分房型预计房费或房数与全店预测不符，本轮保留原快照")
    if difference:
        print(f"北斗星房态按当日占用范围汇总房费 {total:.2f} 元，剔除 {len(departing)} 间当日预离房")
    return revenue


def rate(revenue: Decimal, rooms: int) -> Decimal:
    return (revenue / rooms if rooms else Decimal(0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
