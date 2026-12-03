"""北斗星 20006 收银入帐明细，按工作日期补充房租经办信息。"""
from collections import defaultdict

import requests

from bdx_pms.report_viewer import viewer_form, viewer_options, viewer_rows
from bdx_pms.revenue_reports import _day, _number
from OTA采集服务.bdx_login import BASE_URL


PAGE = BASE_URL + "/Report/AccountInDetail_20006"
ENDPOINT = BASE_URL + "/Report/GetAccountInDetails"
FIELDS = {"项目名称", "账号", "房号", "姓名", "金额", "工作日期", "操作员"}
SUBJECT_ALIASES = {"夜核房租": "夜租"}


def parse_entries(pages, day, hotel_name):
    window = f"类型：工作日期 日期：{day} 至：{day} 表类型：全责制"
    details = defaultdict(list)
    for rows in pages:
        heading = {text for row in rows[:5] for text in row.values()}
        if not {hotel_name, "收银入帐明细表", window} <= heading:
            raise ValueError("收银入帐明细的酒店、日期或表类型不符")
        headers = [row for row in rows if FIELDS.issubset(row.values())]
        if len(headers) != 1:
            raise ValueError("收银入帐明细缺少唯一表头")
        columns = {value: index for index, value in headers[0].items()}
        for row in rows:
            posted_day = _day(row.get(columns["工作日期"], ""))
            if posted_day is None:
                continue
            if posted_day != day:
                raise ValueError("收银入帐明细的工作日期不符")
            subject = row.get(columns["项目名称"], "")
            key = (row.get(columns["房号"]), row.get(columns["姓名"]), SUBJECT_ALIASES.get(subject, subject))
            account = row.get(columns["账号"])
            if account and all(key):
                details[key].append((account, _number(row.get(columns["金额"], "")), row.get(columns["操作员"])))
    return details


def fetch_account_entries(session, day, hotel_name):
    query = {"reportId": "20006", "Date": day.isoformat(), "DateTo": day.isoformat(), "QueryType": "0",
             "QueryTypeName": "工作日期", "TableType": "0", "AccountKind": "D"}
    try:
        page = session.get(PAGE, params=query, timeout=20, allow_redirects=False)
        form = viewer_form(viewer_options(page))
        response = session.post(ENDPOINT, params=query, data=form, timeout=20, allow_redirects=False,
                                headers={"Referer": page.url, "X-Requested-With": "XMLHttpRequest"})
        return parse_entries(viewer_rows(response), day, hotel_name)
    except requests.RequestException:
        raise ValueError(f"北斗星 RS01 {day} 收银入帐明细连接失败") from None
    except (KeyError, TypeError):
        raise ValueError(f"北斗星 RS01 {day} 收银入帐明细查看器设置无效") from None
    except ValueError as exc:
        raise ValueError(f"北斗星 RS01 {day} {exc}") from None
