"""采集北斗星 JD01 预订明细。"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.booking_storage import booking_windows, initial_marker, sync_mysql
from bdx_pms.collector import now_shanghai
from bdx_pms.storage import SOURCE
from OTA采集服务.bdx_login import BASE_URL, authenticate

BOOKING_PATH = "/Book/GetBookForRoomtypeData"
STATUSES = {0: "预订", 1: "在住", 2: "离店", 3: "未结离店"}
CHANNELS = {
    "pms": "酒店系统", "weixin": "微信", "jt": "集团", "mobile": "手机端", "ctrip": "携程",
    "zwy": "自我游", "selfhelp": "自助机", "0": "自助机美团", "1": "自助机携程",
    "2": "自助机同程艺龙", "3": "自助机飞猪", "4": "自助机住客通",
}


def request_page(session, start, end, page):
    try:
        response = session.get(
            BASE_URL + BOOKING_PATH, timeout=20, allow_redirects=False,
            headers={"Referer": BASE_URL + "/book/index", "X-Requested-With": "XMLHttpRequest"},
            params={"q_CheckInDate_>=": start.isoformat(), "q_CheckInDate_<": (end + timedelta(days=1)).isoformat(),
                    "Status": "7", "PageIndex": page, "PageSize": 50, "SortField": "ID", "Order": "asc"},
        )
        if response.status_code != 200:
            raise ValueError
        return response.json()
    except (requests.RequestException, ValueError):
        raise ValueError(f"北斗星 JD01 {start} 至 {end} 第 {page} 页查询失败") from None


def fetch_window(session, start, end) -> list[dict]:
    first = request_page(session, start, end, 1)
    if not isinstance(first, dict):
        raise ValueError("北斗星 JD01 分页响应无效")
    pages, total = first.get("pageCount"), first.get("total")
    if type(pages) is not int or type(total) is not int or not 0 <= pages <= total or bool(pages) != bool(total):
        raise ValueError("北斗星 JD01 分页总数无效")

    rows, identities = [], set()
    for page in range(1, max(1, pages) + 1):
        result = first if page == 1 else request_page(session, start, end, page)
        if not isinstance(result, dict) or (result.get("pageNow"), result.get("pageCount"), result.get("total")) != (page, pages, total):
            raise ValueError("北斗星 JD01 页码或总数在查询中发生变化")
        items = result.get("data")
        if not isinstance(items, list) or (total and not items):
            raise ValueError("北斗星 JD01 分页明细缺失")
        for item in items:
            if not isinstance(item, dict) or not item.get("BookDetailID"):
                raise ValueError("北斗星 JD01 预订明细标识缺失")
            identity = (item["BookDetailID"], item.get("CheckInfoID"))
            if identity in identities:
                raise ValueError("北斗星 JD01 预订明细重复")
            identities.add(identity)
            rows.append(item)
    if len(rows) != total:
        raise ValueError("北斗星 JD01 实际行数与分页总数不一致")
    return rows


def text(value):
    return None if value is None else str(value).strip() or None


def date_time(value):
    if not value:
        return None
    try:
        result = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("北斗星 JD01 日期格式无效") from None
    if result.tzinfo is not None:
        raise ValueError("北斗星 JD01 日期包含未预期的时区")
    return result


def room_price(value):
    if value in ("", None):
        return None
    try:
        price = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("北斗星 JD01 房价无效") from None
    if not price.is_finite() or price < 0:
        raise ValueError("北斗星 JD01 房价无效")
    return price


def transform(items, start, end, hotel_id, hotel_code, hotel_name, snapshot):
    groups = {}
    for item in items:
        if (text(item.get("PmsID")) or "").casefold() != hotel_code.casefold():
            raise ValueError("北斗星 JD01 返回的酒店编号与配置不符")
        arrival = date_time(item.get("CheckInDate"))
        if arrival is None or not start <= arrival.date() <= end:
            raise ValueError("北斗星 JD01 返回了预计入住窗口之外的明细")
        status = item.get("Status")
        if status in (4, 5):
            continue
        if status not in STATUSES:
            raise ValueError("北斗星 JD01 返回未识别的预订状态")
        count, canceled = item.get("RoomCount"), item.get("CancelCount")
        if type(count) is not int or type(canceled) is not int or not 0 <= canceled <= count:
            raise ValueError("北斗星 JD01 预订房数或取消房数无效")
        if count == canceled:
            continue
        order, room = text(item.get("No")), text(item.get("RoomTypeName"))
        departure = date_time(item.get("CheckOutDate"))
        if not order or not room or departure is None or departure.date() < arrival.date():
            raise ValueError("北斗星 JD01 单号、房型或预计离店日期无效")
        if status == 0:
            # 已办理入住后的 DateTime 字段可能是实际时刻。窗口始终以预订日期为准。
            planned_arrival = date_time(item.get("CheckInDateTime"))
            planned_departure = date_time(item.get("CheckOutDateTime"))
            if planned_arrival is not None and planned_arrival.date() == arrival.date():
                arrival = planned_arrival
            if planned_departure is not None and planned_departure.date() == departure.date():
                departure = planned_departure
        price, price_type = room_price(item.get("Price")), text(item.get("PriceCodeName"))
        key = (order, room, arrival, departure, price, price_type, status)
        if key not in groups:
            channel = text(item.get("Channel"))
            groups[key] = {
                "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE,
                "order_id": order, "booking_time": date_time(item.get("CreateTime") or item.get("BookDate")),
                "contact": text(item.get("ContactPerson")), "guest_source": text(item.get("ChannelName")) or CHANNELS.get(channel, channel),
                "arrival_time": arrival, "departure_time": departure, "room_type_name": room,
                "room_count": 0, "room_price": price, "price_type": price_type, "booking_status": STATUSES[status],
                "remarks": text(item.get("Remark")), "operator_name": text(item.get("StaffName")), "snapshot_time": snapshot,
            }
        groups[key]["room_count"] += count - canceled
    return list(groups.values())


def collect(hotel_id, hotel_code, username, password, configured_name, *, initial, snapshot, clock=now_shanghai):
    if not (hotel_id and hotel_code and username and password):
        raise ValueError("请配置酒店 ID 及北斗星酒店编号、账号和密码")
    windows = booking_windows(snapshot.date(), initial)
    rows = []
    with requests.Session() as session:
        name = authenticate(session, hotel_code, username, password)
        if not name or (configured_name and name != configured_name):
            raise ValueError("北斗星 JD01 登录返回的酒店名称缺失或与配置不符")
        for start, end in windows:
            data = fetch_window(session, start, end)
            rows.extend(transform(data, start, end, hotel_id, hotel_code, name, snapshot))
    if clock().date() != snapshot.date():
        raise ValueError("北斗星 JD01 采集跨过日期边界，本轮不写入")
    return rows, windows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只查询并校验，不写入数据库")
    args = parser.parse_args(argv)
    hotel_id = os.getenv("HOTEL_ID", "").strip()
    hotel_code = os.getenv("BDX_PMS_HOTEL_CODE", "").strip()
    marker = initial_marker(hotel_id, hotel_code)
    initial = not marker.exists()
    snapshot = now_shanghai().replace(microsecond=0)
    try:
        rows, windows = collect(
            hotel_id, hotel_code, os.getenv("BDX_PMS_USERNAME", "").strip(), os.getenv("BDX_PMS_PASSWORD", ""),
            os.getenv("BDX_PMS_HOTEL_NAME", "").strip(), initial=initial, snapshot=snapshot,
        )
        if not args.dry_run:
            sync_mysql(rows, hotel_id, windows, snapshot)
            if initial:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
        span = "、".join(f"{start} 至 {end}" for start, end in windows)
        print(f"北斗星 JD01 {'验证' if args.dry_run else '入库'}完成，{span}，{len(rows)} 条")
        return 0
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"北斗星 JD01 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
