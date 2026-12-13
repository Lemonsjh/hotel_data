"""通过选住单店后台打开新报表中心，并核对报表会话所属门店。"""

from contextlib import closing, contextmanager
from copy import deepcopy
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from xuanzhu_pms.common import check
from xuanzhu_pms.xuanzhu_login import HOME_URL
from xuanzhu_pms.sessions import reusable
from xuanzhu_pms.xuanzhu_room_status import ADMIN, admin_session, read_admin_page, request

REPORT_ORIGIN = "https://report.51xuanzhu.com"
REPORT_SERVER = "https://reportsrv.51xuanzhu.com/reportserver"
AUTH_URL = REPORT_SERVER + "/tool/parseToken"

def _result(payload, result_type=dict):
    if isinstance(payload, dict) and payload.get("retcode") == 0 and isinstance(payload.get("retdata"), result_type):
        return payload["retdata"]
    raise ValueError("选住新报表中心未返回有效数据")

def _open_report_center(cookie, hotel_code):
    with admin_session(cookie) as session:
        home = request(session, "GET", HOME_URL, allow_redirects=False)
        admin = read_admin_page(home.text, hotel_code)
        shops = admin.shops.get(hotel_code, set())
        check(len(shops) == 1, "选住后台未能确认新报表中心对应的门店")
        response = request(session, "POST", ADMIN + "/admin/do/report/openNewReport", json={},
                           headers={"Referer": HOME_URL, "X-Requested-With": "XMLHttpRequest"},
                           allow_redirects=False)
    url = _result(response.json()).get("url") or ""
    parsed = urlsplit(url)
    if f"{parsed.scheme}://{parsed.netloc}" != REPORT_ORIGIN or not parse_qs(parsed.query).get("token"):
        raise ValueError("选住后台未返回可用的新报表中心入口")
    return url, admin.identity["hotel_name"], next(iter(shops))

def _query(page, auth, path, params, result_type, require_shop_id, as_form):
    body = {**params, "shopId": auth["shopId"], "userId": auth["userId"]}
    response = page.request.post(
        REPORT_SERVER + path, **({"form": body} if as_form else {"data": body}),
        headers={"Origin": REPORT_ORIGIN, "Referer": REPORT_ORIGIN + "/",
                 "accessToken": auth["accessToken"], "domain": auth["domain"]},
        timeout=25000, max_redirects=0,
    )
    check(response.status == 200, f"选住新报表中心查询失败（HTTP {response.status}）")
    report = _result(response.json(), result_type)
    if (isinstance(report, dict) and (require_shop_id or "shopId" in report)
            and str(report.get("shopId")) != str(auth["shopId"])):
        raise ValueError("选住新报表响应的门店与配置不符")
    return report

@reusable
@contextmanager
def report_session(cookie, hotel_code):
    url, hotel_name, shop_id = _open_report_center(cookie, hotel_code)
    try:
        with sync_playwright() as pw, closing(pw.chromium.launch(channel="msedge", headless=True)) as browser:
            page = browser.new_page()
            with page.expect_response(lambda r: r.url == AUTH_URL and r.request.method == "POST", timeout=20000) as pending:
                page.goto(url, wait_until="domcontentloaded", timeout=18000)
            auth = _result(pending.value.json())
            check(str(auth.get('shopId')) == shop_id, "选住新报表中心门店与后台配置不符")
            check(all(auth.get(k) for k in ('userId', 'accessToken', 'domain')), "选住新报表中心未建立有效会话")

            cache = {}

            def query(path, params, *, result_type=dict, require_shop_id=True, as_form=False):
                if path != "/business-day-report/detail/complex-report" or as_form or not require_shop_id:
                    return _query(page, auth, path, params, result_type, require_shop_id, as_form)
                key = (result_type, tuple(sorted(params.items())))
                if key not in cache:
                    cache[key] = _query(page, auth, path, params, result_type, require_shop_id, as_form)
                return deepcopy(cache[key])

            yield hotel_name, query
    except PlaywrightError as exc:
        raise ValueError(f"选住新报表中心无法建立会话或读取报表（{type(exc).__name__}）") from None
