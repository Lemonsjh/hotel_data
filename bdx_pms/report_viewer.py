"""北斗星 Stimulsoft 报表查看器的共用请求参数和数据行。"""
from __future__ import annotations

import base64
import json
import re
from html import unescape


def table_rows(content: str) -> list[dict[int, str]]:
    # Viewer 为报表对齐插入了空单元格，按 colspan 计算列号以支持某些行的空值。
    rows = []
    for line in re.findall(r"<tr\b[^>]*>(.*?)</tr>", content, re.I | re.S):
        row = {}
        column = 0
        for attrs, inner in re.findall(r"<td\b([^>]*)>(.*?)</td>", line, re.I | re.S):
            value = " ".join(unescape(re.sub(r"<[^>]+>", "", inner)).split())
            if value:
                row[column] = value
            span = re.search(r"""\bcolspan\s*=\s*["']?(\d+)""", attrs, re.I)
            column += int(span[1]) if span else 1
        if row:
            rows.append(row)
    return rows


def viewer_options(response):
    if response.status_code != 200:
        raise ValueError("报表页面不可用")
    _, marker, tail = response.text.partition("new StiJsViewer({options:")
    if not marker:
        raise ValueError("页面缺少报表查看器设置")
    return json.JSONDecoder().raw_decode(tail.lstrip())[0]


def viewer_form(options):
    parameters = {key: options[key] for key in (
        "viewerId", "routes", "formValues", "clientGuid", "reportDesignerMode",
    )}
    parameters.update({key: options["server"][key] for key in (
        "cacheMode", "cacheTimeout", "cacheItemPriority", "useRelativeUrls",
        "passQueryParametersForResources", "passQueryParametersToReport",
    )})
    parameters.update(pageNumber=0, reportType="Report", zoom=100, viewMode="Continuous",
                      version=options["shortProductVersion"])
    return {
        "stiweb_component": "Viewer", "stiweb_action": "GetReport",
        "stiweb_parameters": base64.b64encode(json.dumps(parameters).encode()).decode(),
    }


def _report_content(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("pagesArray"), list):
        raise ValueError("报表未返回有效数据")
    pages = [item.get("content") for item in payload["pagesArray"] if isinstance(item, dict)]
    if not pages or len(pages) != payload.get("pagesCount") or not all(isinstance(page, str) and page for page in pages):
        raise ValueError("报表页数不完整")
    return pages


def report_rows(payload):
    return [table_rows(page) for page in _report_content(payload)]


def viewer_content(response):
    if response.status_code != 200:
        raise ValueError("报表查询失败")
    payload = json.loads(response.content)
    if isinstance(payload, str):
        payload = json.loads(payload)
    return _report_content(payload)


def viewer_rows(response):
    return [table_rows(page) for page in viewer_content(response)]
