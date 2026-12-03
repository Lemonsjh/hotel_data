"""北斗星 40029 经理日报的全店当日及月内累计。"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import requests

from bdx_pms.report_viewer import viewer_form, viewer_options, viewer_rows
from bdx_pms.revenue_reports import _number
from OTA采集服务.bdx_login import BASE_URL


VIEWER_URL = BASE_URL + "/Report/ManagerDailyReport_40029"
REPORT_URL = BASE_URL + "/Report/GetManagerDaily"
ROOM_FIELDS = {
    "客房总房数": "room_count", "空房数": "remaining_rooms", "房间出租数": "room_nights",
    "出租率(%)": "occupancy_rate", "平均房价": "adr", "RevPAR": "revpar",
}


def _viewer_form(session, query):
    form = getattr(session, "_bdx_manager_daily_form", None)
    if form is None:
        response = session.get(VIEWER_URL, params=query, timeout=20, allow_redirects=False)
        form = viewer_form(viewer_options(response))
        session._bdx_manager_daily_form = form
    return form


def _check_heading(rows, day, hotel_name):
    header = {value for row in rows[0][:5] for value in row.values()}
    if not hotel_name or not {hotel_name, "经理日报表二", f"日期：{day} 至：{day}"} <= header:
        raise ValueError("经理日报的酒店、日期或标题不符")


def _daily_metrics(rows):
    values = {}
    for page in rows:
        for row in page:
            grouped = row.get(0) in {"客房分析", "预订信息"}
            label = row.get(1 if grouped else 0)
            if label == "【房租合计】":
                field, column = "room_revenue", 2
            elif label in ROOM_FIELDS:
                field, column = ROOM_FIELDS[label], 2 if grouped else 1
            elif label == "预订笔数" and row.get(0) == "预订信息" and 2 in row:
                field, column = "orders_today", 2
            else:
                continue
            if field in values or column not in row:
                raise ValueError(f"经理日报的{label}缺失或重复")
            values[field] = _number(row[column])
    if not {"room_revenue", *ROOM_FIELDS.values()} <= values.keys():
        raise ValueError("经理日报缺少营业指标")
    for field in ("room_count", "remaining_rooms", "orders_today"):
        if field not in values:
            continue
        value = values[field]
        if value < 0 or value != int(value):
            raise ValueError(f"经理日报的 {field} 无效")
        values[field] = int(value)
    nights = values["room_nights"]
    if nights < 0 or values["occupancy_rate"] < 0:
        raise ValueError("经理日报的间夜或出租率无效")
    values["room_revenue"] = values["room_revenue"].quantize(Decimal("0.01"))
    values["sold_rooms"] = int(nights) if nights == int(nights) else None
    values.setdefault("orders_today", None)
    return values


def _monthly_totals(rows):
    # 房租行使用独立列布局，客房分析区的合并标题额外占一列。
    columns = {"【房租合计】": ("room_revenue", 5), "房间出租数": ("room_nights", 3),
               "客房总房数": ("room_count", 3)}
    values = {}
    for page in rows:
        for row in page:
            grouped = row.get(0) == "客房分析"
            label = row.get(1 if grouped else 0)
            if label not in columns:
                continue
            field, column = columns[label]
            column += grouped
            if field in values or column not in row:
                raise ValueError(f"经理日报本月累计的{label}缺失或重复")
            values[field] = _number(row[column])
    if len(values) != len(columns):
        raise ValueError("经理日报缺少本月累计指标")
    return values


def _fetch_manager(session, day, hotel_name, report, parse):
    query = {"reportId": "40029", "Date": day.isoformat(), "DateTo": day.isoformat(), "Type": "0"}
    try:
        form = _viewer_form(session, query)
        response = session.post(
            REPORT_URL, params=query, data=form, timeout=20, allow_redirects=False,
            headers={"Referer": VIEWER_URL, "X-Requested-With": "XMLHttpRequest"},
        )
        rows = viewer_rows(response)
        _check_heading(rows, day, hotel_name)
        return parse(rows)
    except requests.RequestException:
        raise ValueError(f"北斗星 {report} {day} 经理日报连接失败") from None
    except (KeyError, TypeError, json.JSONDecodeError):
        raise ValueError(f"北斗星 {report} {day} 经理日报未返回有效数据") from None
    except ValueError as exc:
        raise ValueError(f"北斗星 {report} {day} {exc}") from None


def fetch_manager_daily(session, day: date, hotel_name: str) -> dict:
    return _fetch_manager(session, day, hotel_name, "JY01", _daily_metrics)


def fetch_manager_month(session, day: date, hotel_name: str) -> dict:
    return _fetch_manager(session, day, hotel_name, "JY03", _monthly_totals)
