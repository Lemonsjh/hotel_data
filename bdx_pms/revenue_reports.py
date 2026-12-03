"""北斗星夜审前房租与当天出租预测报表。"""
from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from typing import NamedTuple

import requests

from bdx_pms.report_viewer import viewer_form, viewer_options, viewer_rows
from OTA采集服务.bdx_login import BASE_URL


class NightRent(NamedTuple):
    room_no: str
    room_type: str
    amount: Decimal
    checkout: date


class RentalForecast(NamedTuple):
    amount: Decimal
    occupied_rooms: int
    departing_rooms: int


def _report_rows(session, endpoint, page_path, query):
    try:
        page = session.get(BASE_URL + page_path, params=query, timeout=20, allow_redirects=False)
        form = viewer_form(viewer_options(page))
        response = session.post(
            BASE_URL + endpoint, params=query, data=form, timeout=20, allow_redirects=False,
            headers={"Referer": page.url, "X-Requested-With": "XMLHttpRequest"},
        )
        return viewer_rows(response)
    except (KeyError, TypeError, ValueError, requests.RequestException):
        raise ValueError(f"北斗星报表 {query['reportId']} 查询失败或页数不完整") from None


def _number(value: str) -> Decimal:
    if not re.fullmatch(r"-?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", value):
        raise ValueError("北斗星报表的房价、房租或房数无效")
    return Decimal(value.replace(",", ""))


def _day(value: str) -> date | None:
    if re.fullmatch(r"[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}", value):
        return date(*map(int, re.split(r"[-/]", value)))
    return None


def _night_audit(pages: list[list[dict[int, str]]]) -> list[NightRent]:
    required = {"房号", "房型", "房价", "入住日", "离店日"}
    result, seen_rooms, totals = [], set(), []
    for rows in pages:
        columns = {}
        for row in rows:
            if required.issubset(row.values()):
                columns = {value: col for col, value in row.items() if value in required}
                continue
            values = list(row.values())
            for index, value in enumerate(values[:-1]):
                if value in {"总房价：", "总房价:"}:
                    totals.append(_number(values[index + 1]))
            if not columns or not _day(row.get(columns["入住日"], "")):
                continue
            room_no = row.get(columns["房号"], "")
            room_type = row.get(columns["房型"], "")
            checkout = _day(row.get(columns["离店日"], ""))
            if not room_no or not room_type or room_no in seen_rooms or checkout is None:
                raise ValueError("北斗星夜审前房租审核报表的在住房间明细不完整或重复")
            result.append(NightRent(room_no, room_type, _number(row.get(columns["房价"], "")), checkout))
            seen_rooms.add(room_no)
    if totals != [sum((row.amount for row in result), Decimal(0))]:
        raise ValueError("北斗星夜审前房租审核报表的明细与总房价不一致")
    return result


def _forecast(pages: list[list[dict[int, str]]], stay_date: date) -> RentalForecast:
    required = {"日期", "预计房租", "预计在住房数", "预离房数"}
    matches = []
    for rows in pages:
        columns = {}
        for row in rows:
            if required.issubset(row.values()):
                columns = {value: col for col, value in row.items() if value in required}
            elif columns and _day(row.get(columns["日期"], "")) == stay_date:
                count = _number(row.get(columns["预计在住房数"], ""))
                departing = _number(row.get(columns["预离房数"], ""))
                if any(n < 0 or n != int(n) for n in (count, departing)):
                    raise ValueError("北斗星当天预计在住房数或预离房数无效")
                matches.append(RentalForecast(_number(row.get(columns["预计房租"], "")), int(count), int(departing)))
    if len(matches) != 1:
        raise ValueError("北斗星出租预测分析报表的当天行缺失或重复")
    return matches[0]


def fetch_rent_reports(session, stay_date: date) -> tuple[list[NightRent], RentalForecast]:
    night_pages = _report_rows(session, "/Report/GetNightBeforeRent", "/Report/NightBeforeRent_30001",
                               {"reportId": "30001"})
    current_pages = _report_rows(
        session, "/Report/GetRoomRentalForecast", "/Report/RoomRentalForecast_10042",
        {"reportId": "10042", "Date": stay_date.isoformat(), "DateTo": (stay_date + timedelta(days=1)).isoformat()},
    )
    forecast = _forecast(current_pages, stay_date)
    return _night_audit(night_pages), forecast
