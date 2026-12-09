"""Rezen One 只读 JSON 接口。异常里不带响应正文或会话。"""
from __future__ import annotations

from urllib.parse import urlsplit

import requests


DEFAULT_BASE = "https://one.rezen.tech"
FORECAST_PATH = "/hotel_api/hotel/rsvaccount/querySalesForecastData"
MERGE_PATH = "/hotel_api/merge/merge"
CHART_DATA = "/hotel_api/room/getRoomChartData"
CHART_AVAILABLE = "/hotel_api/room/queryRoomChartAvailable"
ACCOUNTS_PATH = "/hotel_api/hotel/rsvaccount/queryRsvAccountList"
HOTEL_INFO_PATH = "/hotel_api/master/getHotelBusinessInfosByHotelUnitCds"


def origin_of(base_url: str) -> str:
    parsed = urlsplit(str(base_url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host == "rezen.tech" or host.endswith(".rezen.tech")):
        raise ValueError("Rezen 接口地址无效")
    return f"https://{parsed.netloc}"


def post_json(base_url: str, session_token: str, path: str, payload: dict, timeout: int = 30,
             cookie: str = "") -> dict:
    origin = origin_of(base_url)
    headers = {"Accept": "application/json", "Origin": origin, "Referer": origin + "/",
               "rezensid": session_token, "x-rezenone-sessionid": session_token}
    if cookie:
        headers["Cookie"] = cookie
    try:
        response = requests.post(
            origin + path, json=payload, timeout=timeout, allow_redirects=False, headers=headers)
    except requests.RequestException:
        raise RuntimeError("Rezen 请求失败，请检查网络和登录状态") from None
    if response.status_code != 200:
        raise RuntimeError(f"Rezen 接口 HTTP {response.status_code}，请检查登录状态")
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError("Rezen 接口未返回有效成功响应，请检查登录状态") from None
    code = data.get("retcode") if isinstance(data, dict) else None
    if not isinstance(data, dict) or code != 0:
        detail = str(code) if isinstance(code, int) else "异常"
        raise RuntimeError(f"Rezen 接口业务状态 {detail}，请检查登录状态")
    return data


def _part(merged: dict, path: str) -> dict:
    body = merged.get("body")
    part = body.get(path) if isinstance(body, dict) else None
    if not isinstance(part, dict) or part.get("retcode") != 0 or not isinstance(part.get("body"), dict):
        raise RuntimeError("Rezen 房态接口业务状态异常，请检查登录状态")
    return part["body"]


def fetch_hotel_code(base_url: str, session_token: str, *, cookie: str = "") -> str:
    """从当前会话的一条账户记录读出酒店代码。"""
    response = post_json(base_url, session_token, ACCOUNTS_PATH, {
        "page": True, "pageSize": 1, "pageNum": 1,
        "rsvAcctStusList": ["I", "O", "R"], "pseudoFlgList": ["NML"],
    }, timeout=8, cookie=cookie)
    body = response.get("body")
    listing = body.get("rsvAccountInfoList") if isinstance(body, dict) else None
    rows = listing.get("records") if isinstance(listing, dict) else None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return ""
    return str(rows[0].get("htlCd") or "").strip()


def fetch_hotel_identity(base_url: str, session_token: str, *, cookie: str = "") -> tuple[str, str]:
    """读取当前酒店的代码，并按该代码获取官方名称。"""
    code = fetch_hotel_code(base_url, session_token, cookie=cookie)
    if not code:
        return "", ""
    try:
        response = post_json(base_url, session_token, HOTEL_INFO_PATH, {"hotelUnitCds": [code]},
                             timeout=8, cookie=cookie)
    except RuntimeError:
        return code, ""
    body = response.get("body")
    hotel = body.get(code) if isinstance(body, dict) else None
    if not isinstance(hotel, dict) or str(hotel.get("hotelCode") or "").strip() != code:
        return code, ""
    name = hotel.get("hotelName")
    return code, name.strip() if isinstance(name, str) else ""


def fetch_hotel_name(base_url: str, session_token: str, *, cookie: str = "") -> str:
    return fetch_hotel_identity(base_url, session_token, cookie=cookie)[1]


def fetch_room_chart(base_url: str, session_token: str, timeout: int = 30, cookie: str = "") -> tuple[dict, dict]:
    merged = post_json(base_url, session_token, MERGE_PATH,
                        {CHART_DATA: {}, CHART_AVAILABLE: {}}, timeout, cookie)
    return _part(merged, CHART_AVAILABLE), _part(merged, CHART_DATA)


def fetch_room_type_forecast(base_url: str, session_token: str, start_date: str,
                             view_days: int, include_tax: str, timeout: int = 30,
                             cookie: str = "") -> dict:
    return post_json(base_url, session_token, FORECAST_PATH, {
        "startDate": start_date, "viewDays": view_days,
        "isIncludeTax": include_tax, "salesForecastType": "ROOMTYP",
    }, timeout, cookie)
