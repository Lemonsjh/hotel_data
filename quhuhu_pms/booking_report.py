"""去呼呼 JD01 预订明细：按入住日期分页抓取宾客订单列表（全部状态，逐间保留）。"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from itertools import count
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.booking_storage import booking_windows, initial_marker, sync_mysql
from quhuhu_pms.common import MAPPING_PLATFORM, SOURCE, batch, check, dec, now_shanghai, order_id_of, parse_dt, quhuhu_session, run, to_int

PAGE_SIZE = 50


def parse_booking_row(item: dict, start: date, end: date, base: dict) -> dict | None:
    arrival = parse_dt(item.get("realCheckInTime")) or parse_dt(item.get("checkInDate"))
    departure = parse_dt(item.get("realCheckOutTime")) or parse_dt(item.get("checkOutDate"))
    check(arrival is not None, f"去呼呼 JD01 订单 {item.get('orderNo')} 缺少入住时间")
    if not (start <= arrival.date() <= end):
        return None
    order_id = order_id_of(item, fallback=str(item.get("stayNo") or ""))
    rt_name = str(item.get("roomTypeName") or "").strip()
    check(bool(order_id) and bool(rt_name), "去呼呼 JD01 缺少订单号或房型名称")
    qty = to_int(item.get("roomNum", 1), f"JD01({order_id}).roomNum")
    check(qty >= 1, f"去呼呼 JD01 订单 {order_id} 房间数无效")
    raw_price = item.get("realPrice")
    price = dec(raw_price, f"JD01({order_id}).realPrice", quant="0.01") if raw_price not in (None, "") else None
    pay_type = str(item.get("bookingTypeName") or "").strip() or None
    contact = str(item.get("contact") or item.get("mainGstName") or item.get("name") or "").strip() or None
    return {
        **base,
        "order_id": order_id,
        "booking_time": parse_dt(item.get("orderDate")),
        "contact": contact,
        "guest_source": str(item.get("channelName") or "").strip() or None,
        "member_level": str(item.get("memberCardType") or "").strip() or None,
        "arrival_time": arrival,
        "departure_time": departure,
        "room_type_name": rt_name,
        "room_type_id": None,
        "room_count": qty,
        "price_type": pay_type,
        "room_price": price,
        "prepayment": None,
        "guarantee_method": pay_type,
        "booking_status": str(item.get("statusName") or "").strip() or None,
        "hold_time": parse_dt(item.get("cutOffTime")),
        "remarks": str(item.get("remark") or "").strip() or None,
        "operator_name": None,
    }


def fetch_window(api, start: date, end: date, base: dict, seen_stays: set[str]) -> list[dict]:
    rows, expected = [], None
    fetched = 0
    for page in count(1):
        check(page <= 200, "去呼呼 JD01 订单分页过多，本轮中止")
        data = api(
            "POST", "/api/guestOrderList/queryList.do",
            data={
                "pageSize": PAGE_SIZE, "pageNum": page, "queryType": 0, "queryOrder": "orderStatus",
                "searchDateType": "CheckInDate", "startDate": start.isoformat(), "endDate": end.isoformat(),
            },
            label=f"JD01({start}~{end} p{page})",
        )
        check(isinstance(data, dict), "去呼呼 JD01 订单列表返回格式无效")
        total = to_int(data.get("rowCount", 0), "JD01.rowCount")
        check(expected is None or expected == total, "去呼呼 JD01 翻页期间订单总数发生变化，本轮重试")
        expected = total
        items = data.get("orderInfoList") or []
        check(isinstance(items, list), "去呼呼 JD01 订单列表明细格式无效")
        if total == 0:
            return []
        check(bool(items), "去呼呼 JD01 订单分页不完整")
        for item in items:
            sno = str(item.get("stayNo") or item.get("id") or "").strip()
            check(bool(sno), "去呼呼 JD01 明细缺少唯一客单标识")
            if sno in seen_stays:
                continue
            seen_stays.add(sno)
            row = parse_booking_row(item, start, end, base)
            if row is not None:
                rows.append(row)
        fetched += len(items)
        if fetched >= total:
            return rows


def collect(hotel_id, username, password, configured_name, snapshot: datetime, windows, clock=now_shanghai) -> list[dict]:
    seen_stays: set[str] = set()
    rows: list[dict] = []
    with quhuhu_session(username, password, configured_name) as (hotel_name, api):
        base = batch(hotel_id, hotel_name, snapshot)
        for start, end in windows:
            rows.extend(fetch_window(api, start, end, base, seen_stays))
    check(clock().date() == snapshot.date(), "去呼呼 JD01 采集跨过日期边界，本轮不写入")
    return rows


def execute(hotel_id, username, password, configured_name, snapshot, dry):
    marker = initial_marker(hotel_id, username, provider="quhuhu")
    initial = not marker.exists()
    windows = booking_windows(snapshot.date(), initial)
    rows = collect(hotel_id, username, password, configured_name, snapshot, windows)
    if not dry:
        sync_mysql(rows, hotel_id, windows, snapshot, source=SOURCE, mapping_platform=MAPPING_PLATFORM)
        if initial:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
    by_status = Counter(r["booking_status"] or "未知" for r in rows)
    return f"{windows[0][0]} 至 {windows[-1][1]}，{len(rows)} 行，各状态 {dict(by_status)}"


def main(argv=None) -> int:
    return run("jd01", argv, execute)


if __name__ == "__main__":
    raise SystemExit(main())
