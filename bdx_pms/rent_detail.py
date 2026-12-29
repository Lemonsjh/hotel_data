"""北斗星 20040 全店房租日报明细。"""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from html import unescape

import requests

from bdx_pms.report_viewer import table_rows, viewer_content, viewer_form, viewer_options
from bdx_pms.revenue_reports import _number
from OTA采集服务.bdx_login import BASE_URL


VIEWER_URL = BASE_URL + "/Report/RentReport_20040"
REPORT_URL = BASE_URL + "/Report/GetRentReports"
SUBJECTS = ("夜租", "全日租", "半日租", "房租调整", "钟点房", "加床费", "小时租", "其它房租")
DETAIL_FIELDS = {"客类": "customer_source", "房号": "room_no", "房型": "room_type_name",
                 "姓名": "guest_name", "协议单位": "company_name"}
CHECKIN_LINK = re.compile(
    r"javascript:\s*fn_Getroominfro\(\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'[^']*'\s*,\s*'[^']*'\s*\)\s*;?\s*", re.I,
)


def _checkin_no(markup, room_no):
    # 报表房号链接的第二个参数是房间详情的入住编号 No。
    hrefs = re.findall(r"""<a\b[^>]*?\bhref\s*=\s*(["'])(.*?)\1""", markup, re.I | re.S)
    links = [match.groups() for _, href in hrefs if (match := CHECKIN_LINK.fullmatch(unescape(href)))]
    if not links:
        return None
    if len(links) != 1 or links[0][0] != room_no:
        raise ValueError("房租明细的入住编号链接与房号不符")
    return links[0][1] or None


def _stay_row(row, columns, markup):
    stay = {field: row.get(columns[label]) for label, field in DETAIL_FIELDS.items()}
    if not stay["room_no"] or not stay["room_type_name"]:
        raise ValueError("房租明细缺少房号或房型")
    stay["checkin_no"] = _checkin_no(markup, stay["room_no"])
    for label, field in (("入住", "checkin_time"), ("离店", "checkout_time")):
        value = row.get(columns.get(label + "日期"))
        try:
            # 查看器可能用空格或换行标签分隔日期和时间。
            stay[field] = datetime.strptime(value.replace(" ", ""), "%Y年%m月%d日%H:%M") if value else None
        except ValueError:
            raise ValueError(f"房租明细{label}时间无效") from None
    price = row.get(columns["房价"])
    stay["room_daily_price"] = _number(price) if price else None
    stay["room_nights"] = _number(row.get(columns["间夜"], "0"))
    stay["charges"] = {subject: _number(row[columns[subject]]) for subject in SUBJECTS if columns[subject] in row}
    return stay


def _parse_rent_detail(pages, day: date, hotel_name: str) -> list[dict]:
    required = set(DETAIL_FIELDS) | {"入住日期", "房价", "间夜", *SUBJECTS}
    window = f"工作日期：{day} 至：{day} 类型：全部"
    details = []
    grand_totals = []
    for index, page in enumerate(pages, 1):
        markups = re.findall(r"<tr\b[^>]*>.*?</tr>", page, re.I | re.S)
        rows = [(row, markup) for markup in markups for row in table_rows(markup)]
        heading = {text for row, _ in rows[:4] for text in row.values()}
        if not hotel_name or not {hotel_name, "房租日报表", window, f"{index}/{len(pages)} 页 Page"} <= heading:
            raise ValueError("房租日报的酒店、日期或页码不符")
        headers = [(i, row) for i, (row, _) in enumerate(rows) if required <= set(row.values())]
        if len(headers) != 1:
            raise ValueError("房租日报缺少唯一的房租明细表头")
        header_index, header = headers[0]
        columns = {label: col for col, label in header.items()}
        for row, markup in rows[header_index + 1:]:
            total = row.get(columns["房型"], "")
            _, separator, rent_sum = total.partition("房租小计：")
            subsection = not row.get(columns["房号"]) and bool(separator)
            if row.get(columns["客类"]) == "全部合计：":
                if index != len(pages) or not subsection:
                    raise ValueError("房租日报全部合计缺失或位置不符")
                grand_totals.append((row, columns, _number(rent_sum)))
            elif not subsection:
                details.append(_stay_row(row, columns, markup))
    if len(grand_totals) != 1:
        raise ValueError("房租日报缺少唯一的全部合计")

    grand, columns, total_rent = grand_totals[0]
    total_nights = _number(grand.get(columns["间夜"], "0"))
    nights = sum((line["room_nights"] for line in details), Decimal(0))
    charges = {key: sum((line["charges"].get(key, Decimal(0)) for line in details), Decimal(0)) for key in SUBJECTS}
    if (nights != total_nights or sum(charges.values()) != total_rent
            or any(charges[key] != _number(grand.get(columns[key], "0")) for key in SUBJECTS)):
        raise ValueError("房租明细的间夜、房租或收费科目与全部合计不符")
    return details


def fetch_rent_detail(session, day: date, hotel_name: str) -> list[dict]:
    query = {"reportId": "20040", "Date": day.isoformat(), "DateTo": day.isoformat(), "Type": "0", "TypeName": "全部"}
    try:
        page = session.get(VIEWER_URL, params=query, timeout=20, allow_redirects=False)
        form = viewer_form(viewer_options(page))
        response = session.post(REPORT_URL, params=query, data=form, timeout=20, allow_redirects=False,
                                headers={"Referer": page.url, "X-Requested-With": "XMLHttpRequest"})
        return _parse_rent_detail(viewer_content(response), day, hotel_name)
    except requests.RequestException:
        raise ValueError(f"北斗星 RS01 {day} 房租日报连接失败") from None
    except (KeyError, TypeError):
        raise ValueError(f"北斗星 RS01 {day} 房租日报查看器设置无效") from None
    except ValueError as exc:
        raise ValueError(f"北斗星 RS01 {day} {exc}") from None
