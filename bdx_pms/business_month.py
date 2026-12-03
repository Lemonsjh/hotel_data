"""北斗星 40031 营业分析报表月统计的单月全店指标。"""
from __future__ import annotations

import re

import requests

from bdx_pms.report_viewer import viewer_form, viewer_options, viewer_rows
from bdx_pms.revenue_reports import _number
from OTA采集服务.bdx_login import BASE_URL


VIEWER_URL = BASE_URL + "/Report/BussinessAnalysisMonth_40031"
REPORT_URL = BASE_URL + "/Report/GetBussinessAnalysisMonth"
MONTH_NAMES = ("一月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月", "十一月", "十二月")
REQUIRED = {"总房数": "room_count", "间夜数": "room_nights", "总房费": "room_revenue"}


def _parse_month(pages, year: int, month: int, hotel_name: str) -> dict | None:
    header = {value for row in pages[0][:5] for value in row.values()}
    windows = {f"楼座：全部 年：{year} 月：{label} 到月：{label}" for label in (str(month), f"{month:02d}")}
    if not hotel_name or not {hotel_name, "营业分析报表月统计"} <= header or not windows & header:
        raise ValueError("月统计报表的酒店、月份或楼座不符")

    rows = [row for page in pages for row in page]
    columns = [row for row in rows if {"月份", *REQUIRED} <= set(row.values())]
    if not columns or any(row != columns[0] for row in columns):
        raise ValueError("月统计报表缺少有效表头")
    position = {label: column for column, label in columns[0].items()}
    month_column = position["月份"]
    details = [row for row in rows if re.fullmatch(r"\d{4}-\d{1,2}", row.get(month_column, ""))]
    if not details:
        totals = [row for row in rows if row.get(month_column) == "合计："]
        if len(totals) != 1:
            raise ValueError("月统计报表缺少所查月份")
        total = totals[0]
        if (_number(total.get(position["总房数"], "0")) == 0
                and all(_number(total.get(position[label], "")) == 0 for label in ("间夜数", "总房费"))):
            return None
        raise ValueError("月统计报表缺少所查月份")
    if len(details) != 1 or details[0][month_column] not in {f"{year:04d}-{month}", f"{year:04d}-{month:02d}"}:
        raise ValueError("月统计报表的营业月份不符或重复")

    row = details[0]
    values = {field: _number(row.get(position[label], "")) for label, field in REQUIRED.items()}
    capacity, nights, revenue = (values[field] for field in REQUIRED.values())
    if capacity == nights == revenue == 0:
        return None
    if capacity <= 0 or capacity != int(capacity) or nights < 0:
        raise ValueError("月统计报表的累计房日或间夜数无效")
    values["room_count"] = int(capacity)
    return values


def fetch_business_month(session, year: int, month: int, hotel_name: str) -> dict | None:
    if not 1 <= month <= 12:
        raise ValueError("北斗星 JY03 查询月份无效")
    month_name = MONTH_NAMES[month - 1]
    query = {"Year": year, "Month": month, "MonthTo": month, "FloorBuilding": "", "FloorBuildingName": "全部",
             "MonthName": month_name, "MonthToName": month_name, "OrderType": "", "OrderField": ""}
    try:
        page = session.get(VIEWER_URL, params=query, timeout=20, allow_redirects=False)
        form = viewer_form(viewer_options(page))
        response = session.post(REPORT_URL, params=query, data=form, timeout=20, allow_redirects=False,
                                headers={"Referer": page.url, "X-Requested-With": "XMLHttpRequest"})
        return _parse_month(viewer_rows(response), year, month, hotel_name)
    except requests.RequestException:
        raise ValueError(f"北斗星 JY03 {year:04d}-{month:02d} 月统计查询连接失败") from None
    except (KeyError, TypeError):
        raise ValueError(f"北斗星 JY03 {year:04d}-{month:02d} 月统计查看器设置无效") from None
    except ValueError as exc:
        raise ValueError(f"北斗星 JY03 {year:04d}-{month:02d} {exc}") from None
