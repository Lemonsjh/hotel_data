"""使用选住收银台房类预测采集当日房型快照。"""

import os
import re
import sys
from contextlib import contextmanager
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xuanzhu_pms.common import MAPPING_PLATFORM, SOURCE, batch, check, metric, now_shanghai, run
from rezen_pms.storage import sync_mysql
from xuanzhu_pms.xuanzhu_login import HOME_URL, parse_hotel_brand
from xuanzhu_pms.sessions import reusable

ADMIN_HOST = "admin.78plat.com"
CASHIER_HOST = "hotel.51xuanzhu.com"
ADMIN = f"https://{ADMIN_HOST}"
CASHIER = f"https://{CASHIER_HOST}"
FORECAST_PATH = "/cashier/do/foomStatusForecast/getRoomForecastData"
SUMMARY_IDS = {"QMD8888888888", "PQMD88", "AQMD88", "RQMD88", "RZQMD88"}
PRICE_FIELDS = {"room_revenue": "titleAdmin7", "adr": "titleAdmin8", "revpar": "titleAdmin10"}
PRICE_SUMMARIES = {"PQMD88", "AQMD88", "RZQMD88"}

class CashierLink(HTMLParser):
    def __init__(self):
        super().__init__()
        self.brand = None
        self.identity = None
        self.shops = {}

    def handle_starttag(self, tag, attributes):
        if tag != "a":
            return
        attrs = dict(attributes)
        if "navbar-brand" in (attrs.get("class") or "").split():
            self.brand = []
        match = re.fullmatch(r"toCashier\(\s*'(\d+)'\s*,\s*'(\d+)'\s*,\s*'https'\s*\);?",
                             (attrs.get("onclick") or "").strip())
        if match:
            shop_code, shop_id = match.groups()
            self.shops.setdefault(shop_code, set()).add(shop_id)

    def handle_data(self, data):
        if self.brand is not None:
            self.brand.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.brand is not None:
            self.identity = parse_hotel_brand(" ".join(" ".join(self.brand).split())) or self.identity
            self.brand = None

@contextmanager
def admin_session(cookie):
    with requests.Session() as session:
        for name, item in SimpleCookie(cookie).items():
            session.cookies.set(name, item.value, domain=ADMIN_HOST)
        yield session

def read_admin_page(html, expected_code):
    parser = CashierLink()
    parser.feed(html)
    check(parser.identity and parser.identity['hotel_code'] == expected_code, "选住后台登录已失效，或当前门店与配置不符")
    return parser

def read_cashier_link(html, expected_code):
    parser = read_admin_page(html, expected_code)
    shops = parser.shops.get(expected_code, set())
    handler = re.search(r"\bfunction\s+toCashier\([^)]*\)\s*\{(.*?)\bfunction\s+openWindowWithPost\(", html, re.S)
    code = re.search(r"\buserCode\s*:\s*['\"]([^'\"\r\n]+)['\"]", handler[1]) if handler else None
    check(len(shops) == 1 and code, "选住后台未返回当前门店的收银台登录入口")
    return parser.identity["hotel_name"], next(iter(shops)), code[1]

def request(session, method, url, *, expected_path=None, **kwargs):
    try:
        response = session.request(method, url, timeout=20, **kwargs)
    except requests.RequestException:
        raise ValueError("选住 PMS 请求失败，请检查网络或重新登录") from None
    actual, expected = urlsplit(response.url), urlsplit(url)
    if (response.status_code != 200 or actual.scheme != "https" or actual.netloc != expected.netloc
            or actual.path.split(";", 1)[0] != (expected_path or expected.path)):
        raise ValueError("选住 PMS 未返回预期页面，请检查登录状态")
    return response

@reusable
@contextmanager
def cashier_session(cookie, hotel_code):
    with admin_session(cookie) as session:
        home = request(session, "GET", HOME_URL, allow_redirects=False)
        hotel_name, shop_id, user_code = read_cashier_link(home.text, hotel_code)
        ticket = request(session, "GET", ADMIN + "/admin/do/operate/shop/login/onekey/getLoginKey",
                         params={"shopCode": hotel_code},
                         headers={"Referer": HOME_URL, "X-Requested-With": "XMLHttpRequest"},
                         allow_redirects=False).json()
        key = ticket.get("result") if isinstance(ticket, dict) else None
        check(isinstance(key, str) and key, "选住后台未返回收银台登录凭据，请重新登录")
        request(session, "GET", f"{CASHIER}/cashier/do/login/onekey/{hotel_code}",
                expected_path="/cashier/do/main", headers={"Referer": HOME_URL},
                params={"shopId": shop_id, "fromUrl": ADMIN + "/admin", "key": key, "userCode": user_code})
        yield session, hotel_name, shop_id

def fetch_forecast(cookie, hotel_code, day):
    with cashier_session(cookie, hotel_code) as (session, hotel_name, _):
        response = request(session, "POST", CASHIER + FORECAST_PATH, allow_redirects=False,
                           headers={"Referer": CASHIER + "/cashier/do/foomStatusForecast/index",
                                    "X-Requested-With": "XMLHttpRequest"},
                           data={"startTime": day, "endTime": day, "styleFlag": "1", "canOvertake": "false",
                                 "canShowLockAndRepair": "true", "showEstimateRoomRate": "true",
                                 "showAveRoomRate": "true", "showRevPAR": "true", "showRevPARZ": "true"})
        return hotel_name, response.json()

def transform(payload, snapshot, hotel_id, hotel_name):
    data = payload.get("retdata") if isinstance(payload, dict) and payload.get("retcode") in (0, "0") else None
    day = snapshot.date().isoformat()
    if not isinstance(data, dict) or data.get("today") != day or data.get("startDay") != day:
        raise ValueError("选住房类预测请求失败，或营业日与采集日期不符")
    resources, events = data.get("resourceList"), data.get("contentList")
    check(isinstance(resources, list) and isinstance(events, list), "选住房类预测未返回房型或当日明细")
    by_type, totals = {}, {}
    for event in events:
        check(isinstance(event, dict), "选住房类预测明细格式无效")
        code = str(event.get("resourceId") or "")
        if code in SUMMARY_IDS:
            if code in PRICE_SUMMARIES and event.get("start") == day and event.get("end") == day:
                totals[code] = event.get("title")
            continue
        if not code or event.get("start") != day or event.get("end") != day or code in by_type:
            raise ValueError("选住房类预测日期不符或房型重复")
        by_type[code] = event
    # 全店零占用时，选住可能只返回全店金额汇总，省略所有房型的三个金额字段。
    zero_prices = (
        all(str(e.get("titleAdmin2")) == "0" and not any(k in e for k in PRICE_FIELDS.values())
            for e in by_type.values())
        and totals.keys() == PRICE_SUMMARIES and all(metric(v, k) == 0 for k, v in totals.items())
    )
    rows = []
    for resource in resources:
        check(isinstance(resource, dict), "选住房型列表格式无效")
        code = str(resource.get("id") or "")
        if code in SUMMARY_IDS:
            continue
        name = str(resource.get("roomTypeName") or "").strip()
        event = by_type.pop(code, None)
        check(code and name and (event is not None), "选住房型和预测明细不能一一对应")
        rows.append({
            **batch(hotel_id, hotel_name, snapshot), "snapshot_hour": snapshot.replace(minute=0, second=0, microsecond=0),
            "stay_date": snapshot.date(), "room_type_name": name, "pms_room_type_id": code,
            "total_rooms": metric(resource.get("roomNum"), "roomNum", integer=True),
            "overbooking_rooms": None,
            "available_rooms": metric(event.get("titleAdmin1"), "titleAdmin1", integer=True),
            "occupied_rooms": metric(event.get("titleAdmin2"), "titleAdmin2", integer=True),
            **{column: metric(0 if zero_prices else event.get(field), field)
               for column, field in PRICE_FIELDS.items()},
        })
    total = metric(data.get("totalRoomNum"), "totalRoomNum", integer=True)
    check(rows and not by_type and sum(r["total_rooms"] for r in rows) == total, "选住房型明细不全或总房数与平台不一致")
    return rows

def execute(hotel_id, code, cookie, snapshot, dry):
    hotel_name, payload = fetch_forecast(cookie, code, snapshot.date().isoformat())
    rows = transform(payload, snapshot, hotel_id, hotel_name)
    check(now_shanghai().date() == snapshot.date(), "选住房态采集跨日，保留上一批快照")
    if not dry:
        sync_mysql(rows, rows, source=SOURCE, mapping_platform=MAPPING_PLATFORM)
    return (f"{snapshot.date()} 房态，{len(rows)} 个房型，"
          f"总房 {sum(row['total_rooms'] for row in rows)}，可订 {sum(row['available_rooms'] for row in rows)}，"
          f"在住及预订 {sum(row['occupied_rooms'] for row in rows)}，预计房费 {sum(row['room_revenue'] for row in rows):.2f}")

def main(argv=None):
    return run("room_status", argv, now_shanghai, execute)

if __name__ == "__main__":
    raise SystemExit(main())
