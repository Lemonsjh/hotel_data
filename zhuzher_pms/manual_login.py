"""住哲云手动登录。选择门店、班次后才进入房态首页。"""
from html import unescape
import re
from urllib.parse import urlsplit

import requests

LOGIN_URL = "https://hotel.zhuzher.com/"
HOME_URL = LOGIN_URL + "rt_index.html"
REPORT_URL = "https://standardcrtapi1.zhuzher.com/"


def open_reports(context):
    """登录时由浏览器完成报表中心的单点登录，不影响房态会话。"""
    try:
        response = context.request.get(REPORT_URL + "creportCenter.html", timeout=15000)
        return (response.ok and response.url.startswith(REPORT_URL + "creportCenter.html")
                and "报表中心" in response.text())
    except Exception:
        return False


class LoginRequired(RuntimeError):
    pass


def browser_cookies(header, url):
    cookies = []
    for part in header.split(";"):
        name, sep, value = part.strip().partition("=")
        if name and sep:
            cookies.append(dict(name=name, value=value, url=url, secure=True))
    return cookies


def restore_session(context, config):
    cookie = config.get("cookie") or ""
    if not cookie:
        return False
    try:
        identity = hotel_identity(cookie)
    except LoginRequired:
        return False
    if config.get("hotel_code") and identity["hotel_code"] != config["hotel_code"]:
        return False
    cookies = browser_cookies(cookie, LOGIN_URL)
    if not cookies:
        return False
    cookies.extend(browser_cookies(config.get("report_cookie") or "", REPORT_URL))
    context.add_cookies(cookies)
    return True


def at_front_desk(page):
    url = urlsplit(page.url)
    return (
        url._replace(query="", fragment="").geturl() == HOME_URL
        and len(page.frames) > 1
        and not page.locator("#uname, #pwd").count()
    )


def hotel_identity(cookie):
    """用待保存的会话读取房态页底栏，核对当前班次所属门店。"""
    try:
        response = requests.get(LOGIN_URL + "buttom.html", timeout=15, allow_redirects=False,
                                headers={"Cookie": cookie, "Referer": LOGIN_URL + "rt_frameset.html"})
    except requests.RequestException:
        raise RuntimeError("住哲云门店查询失败，请检查网络") from None
    if response.status_code >= 500:
        raise RuntimeError(f"住哲云门店查询失败（HTTP {response.status_code}）")
    match = re.search(r"酒店编号[：:]\s*(\d+)\s*</span>\s*<div\b[^>]*>\s*([^<]+)</div>",
                      unescape(response.content.decode("utf-8", "replace")))
    if response.status_code != 200 or not match or not match[2].strip():
        raise LoginRequired("住哲云未返回门店编号和名称，请确认已选班次并进入房态首页")
    return {"hotel_code": match[1], "hotel_name": match[2].strip()}
