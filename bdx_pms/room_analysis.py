"""北斗星 40017 客房分析报表的共用查询和指标校验。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import requests

from OTA采集服务.bdx_login import BASE_URL

REPORT_PAGE = "/Report/RoomAnalyse?ID=40017"


@dataclass(frozen=True)
class RoomMetrics:
    code: str
    name: str
    nights: Decimal
    revenue: Decimal
    capacity: Decimal


def request_json(session, method, path, *, referer, params=None, json=None, report):
    try:
        response = session.request(
            method, BASE_URL + path, params=params, json=json, timeout=20, allow_redirects=False,
            headers={"Referer": BASE_URL + referer, "X-Requested-With": "XMLHttpRequest"},
        )
        if response.status_code != 200:
            raise ValueError
        data = response.json(parse_float=Decimal)
        if not isinstance(data, dict):
            raise ValueError
    except (requests.RequestException, ValueError):
        raise ValueError(f"北斗星 {report} 查询失败（{path}）") from None
    return data


def business_day(session, hotel_code, hotel_name, *, report) -> date:
    info = request_json(session, "POST", "/Default/GetSystemInfo", referer="/Login/SelectShift", report=report)
    if str(info.get("PmsID") or "").casefold() != hotel_code.casefold() or info.get("Name") != hotel_name:
        raise ValueError(f"北斗星 {report} 营业日查询的酒店与配置不符")
    try:
        return datetime.fromisoformat(info.get("SysDate")).date()
    except (TypeError, ValueError):
        raise ValueError(f"北斗星 {report} 无法确认当前营业日") from None


def number(value, field, context):
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{context} {field} 缺失或无效") from None
    if not result.is_finite():
        raise ValueError(f"{context} {field} 缺失或无效")
    return result


def ratio(amount, denominator):
    value = amount / denominator if denominator else Decimal(0)
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def period_items(payload, key, context):
    items = payload.get(key)
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ValueError(f"{context} {key} 无效")
    # 月累计或同比专用行缺少本查询区间的编码和指标。
    return [item for item in items if item.get("Code") or any(
        item.get(field) is not None for field in ("RoomCount", "RoomCharge", "allRoomTypeCount"))]


def room_metrics(payload, context: str) -> list[RoomMetrics]:
    types = period_items(payload, "roomTypeData", context)
    customers = period_items(payload, "customerData", context)
    if not types or not customers:
        if types or customers:
            raise ValueError(f"{context} 缺少房型或客类明细")
        return []

    expected_nights = sum(number(x.get("RoomCount"), "客类间夜", context) for x in customers)
    expected_rent = sum(number(x.get("RoomCharge"), "客类房费", context) for x in customers)
    capacities = {number(x.get("allRoomCount"), "全店房数", context) for x in customers + types}
    if len(capacities) != 1:
        raise ValueError(f"{context} 全店房数不一致")

    seen_codes, seen_names, rows = set(), set(), []
    total_nights = total_rent = total_capacity = Decimal(0)
    for item in types:
        code, name = str(item.get("Code") or "").strip(), str(item.get("Name") or "").strip()
        if not code or not name or code in seen_codes or name in seen_names:
            raise ValueError(f"{context} 房型缺失或重复")
        seen_codes.add(code)
        seen_names.add(name)
        nights = number(item.get("RoomCount"), "房型间夜", context)
        rent = number(item.get("RoomCharge"), "房型房费", context)
        capacity = number(item.get("allRoomTypeCount"), "房型房数", context)
        if nights < 0 or capacity < 0 or capacity != int(capacity):
            raise ValueError(f"{context} 房数或间夜无效")
        total_capacity += capacity
        total_nights += nights
        total_rent += rent
        if code == "YFYF":
            continue
        if not capacity and (nights or rent):
            raise ValueError(f"{context} 有经营指标的房型缺少可核实房数")
        rows.append(RoomMetrics(code, name, nights, rent, capacity))

    if not rows or (total_nights, total_rent, total_capacity) != (expected_nights, expected_rent, capacities.pop()):
        raise ValueError(f"{context} 房型明细与房数或客类合计不一致")
    return rows
