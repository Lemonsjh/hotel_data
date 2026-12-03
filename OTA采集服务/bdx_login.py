"""北斗星 PMS 的账号登录。"""
from __future__ import annotations

import requests


BASE_URL = "http://yd19.pms.bdx-china.com"


def authenticate(session: requests.Session, hotel_code: str, username: str, password: str) -> str:
    """按官网登录表单提交账号，返回平台提供的酒店名称。"""
    try:
        response = session.post(
            BASE_URL + "/login/login",
            data={"PmsId": hotel_code, "Account": username, "password": password, "uid": "", "Identification": ""},
            headers={"Origin": BASE_URL, "Referer": BASE_URL + "/login/index", "X-Requested-With": "XMLHttpRequest"},
            timeout=20,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise ValueError("无法连接北斗星 PMS，请检查网络后重试。") from None
    if response.status_code != 200:
        raise ValueError(f"北斗星登录接口返回 HTTP {response.status_code}。")
    try:
        result = response.json()
    except ValueError:
        raise ValueError("北斗星登录接口未返回有效的登录结果。") from None
    status = result.get("Status") if isinstance(result, dict) else None
    if type(status) not in (bool, int):
        raise ValueError("北斗星登录接口未返回有效的登录结果。")
    if status != 1:
        raise ValueError("北斗星未接受登录，请核对酒店编号、账号和密码。")
    data = result.get("Data")
    hotel_name = data.get("HotelName") if isinstance(data, dict) else None
    return hotel_name.strip() if isinstance(hotel_name, str) else ""
