"""住哲云 JD02：客单查询按昨日实际离店时间筛选，按登记客人保存。"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from OTA采集服务.pms_guest_storage import sync_guest_details
from zhuzher_pms.collector import SOURCE, TZ, plain, table_rows
from zhuzher_pms.daily_report import number, report_session
from zhuzher_pms.manual_login import LOGIN_URL, hotel_identity
from zhuzher_pms.revenue_report import report

STATUSES = {"2": "结账离店", "4": "退房未结"}
PAGE_SIZE = 50


def departures(session, day, status):
    params = dict.fromkeys(("outOrderId", "sgName", "carlicense", "gid", "checkinPerson", "channelId",
                            "agreementCompanyId", "room", "bookPerson", "pricePlanId", "sortFiled",
                            "collation", "housetype"), "")
    params.update(sgStatus=status, edate=f"{day},{day}", pageSize=PAGE_SIZE)
    total = None
    page = 1
    while True:
        params["currentPage"] = page
        response = session.post(LOGIN_URL + "queryCheckinData.html", timeout=20, allow_redirects=False,
                                headers={"X-Requested-With": "XMLHttpRequest"},
                                data={"queryCheckinParam": json.dumps(params)})
        if response.status_code != 200 or not response.content.lstrip().startswith(b"{"):
            raise ValueError("住哲云 JD02 客单查询失败，请核对登录状态")
        payload = response.json()
        if str(payload.get("stateCode")) != "200":
            raise ValueError("住哲云 JD02 客单查询未成功")
        result = payload["resultObj"]
        info, items = result["pageData"], result["tableBody"]
        if total is None:
            total = int(info["count"])
        if (int(info["count"]) != total or int(info["currentPage"]) != page
                or int(info["totalPage"]) != (total + PAGE_SIZE - 1) // PAGE_SIZE
                or not isinstance(items, list) or len(items) != min(PAGE_SIZE, total - (page - 1) * PAGE_SIZE)):
            raise ValueError("住哲云 JD02 客单分页不完整")
        for item in items:
            if str(item["sgStatus"]) != status:
                raise ValueError("住哲云 JD02 离店状态不符")
            yield item
        if page * PAGE_SIZE >= total:
            return
        page += 1


def supplements(session, hotel, day):
    # 1605 按营业日列出，凌晨离店可能仍归在前一天。
    start = day - timedelta(days=1)
    table = report(session, hotel, 1605, "kftfylbRatePlan", "客房退房一览表", sdate=start, edate=day,
                   order="convert(housetype USING gbk)", updown="", comefrom="")
    if len(table) < 5 or table[3][1:2] != [f"退房营业日期：{start} 至 {day}"]:
        raise ValueError("住哲云 JD02 退房报表日期不符")
    result = {}
    for r in table[5:]:
        if len(r) == 18 and r[14].startswith(str(day)):
            key = r[2], r[5], r[13], r[14]
            result[key] = (r[3], r[11], r[15]) if key not in result else (None, None, None)
    return result


def registered(html, item):
    block = re.search(r'id="guestList".*?</table>', html, re.S)
    if not block:
        raise ValueError("住哲云 JD02 订单详情缺少登记客人列表")
    rooms = [[plain(c) for c in r] for r in table_rows(block[0])]
    if any(len(r) < 9 for r in rooms):
        raise ValueError("住哲云 JD02 登记客人列不完整")
    same_room = [r for r in rooms if r[1] == str(item["room"])]
    selected = [r for r in same_room if r[6] == str(item["horderid"])]
    if len(selected) != 1:
        raise ValueError("住哲云 JD02 无法匹配退房客单")
    target = selected[0]
    # 详情页第 8 列是主客标识，第 9 列是同房人数。联房不能当成同住人。
    guests = same_room if int(target[8]) > 1 else selected
    if (len(guests) != int(target[8]) or sum(r[7] == "1" for r in guests) != 1
            or len({r[6] for r in guests}) != len(guests)):
        raise ValueError("住哲云 JD02 同住人数或主客标识不符")
    external = {v.strip() for v in re.findall(r'name="order.outOrders"\s+value="([^"]*)"', html) if v.strip()}
    channel = next(iter(external)) if len(external) == 1 and len(guests) == len(rooms) else None
    if channel and not re.fullmatch(r"[\w.-]+", channel):
        channel = None
    return guests, channel or next(r[4] for r in guests if r[7] == "1") or None


def guest_rows(item, html, extra, day, base, listed=()):
    fields = {cell["id"]: cell["value"] for cell in item["datalist"]}
    gid, room = str(item["gid"]), str(item["room"])
    arrival, departure = (datetime.fromisoformat(fields[k]) for k in ("sdate", "edate"))
    if departure.date() != day or arrival > departure or str(fields["orderid"]) != gid or str(fields["room"]) != room:
        raise ValueError("住哲云 JD02 组单、房号或实际离店时间不符")
    key = gid, room, fields["sdate"], fields["edate"]
    kind, level, operator = extra.get(key, (None, None, None))
    guests, order_id = registered(html, item)
    for guest in guests:
        # 若同住人自己也有客单查询记录，使用本人那条记录的时间、价格及联系方式。
        if guest[6] != str(item["horderid"]) and (gid, guest[6]) in listed:
            continue
        own = guest[6] == str(item["horderid"]) and guest[3] == fields["uname"]
        yield dict(base, business_date=day, order_id=order_id, main_checkin_id=gid, room_number=room,
                   room_type_name=fields["housetype"], customer_name=guest[3] or None,
                   main_checkin_person=int(guest[7] == "1"), arrival_time=arrival, departure_time=departure,
                   room_price=number(str(fields["oprice"]), "JD02"), guest_source=fields["comefrom_title"] or None,
                   checkin_status=STATUSES[str(item["sgStatus"])], order_memo=fields.get("note") or None,
                   customer_mobile=(fields.get("tel") or None) if own else None,
                   id_card_number=(fields.get("cardnum") or None) if own else None,
                   checkin_type=kind or None, member_level=level if own else None, operator_name=operator or None)


def fetch(stamp):
    day = stamp.date() - timedelta(days=1)
    cookie = os.environ["ZHUZHER_COOKIE"]
    rows = []
    with report_session(stamp) as (reports, base), requests.Session() as session:
        session.headers.update(Cookie=cookie, Referer=LOGIN_URL + "pms-new/index.htm")
        items = [item for status in STATUSES for item in departures(session, day, status)]
        listed = {(str(item["gid"]), str(item["horderid"])) for item in items}
        if len(listed) != len(items):
            raise ValueError("住哲云 JD02 退房客单重复")
        extra = supplements(reports, base["hotel_name"], day)
        for item in items:
            params = dict(signid=item["gid"], roomnum=item["room"], status=item["sgStatus"], horderid=item["horderid"])
            response = session.get(LOGIN_URL + "addneworder.html", params=params, timeout=20, allow_redirects=False)
            if response.status_code != 200:
                raise ValueError("住哲云 JD02 退房客单详情查询失败")
            rows.extend(guest_rows(item, response.content.decode("utf-8"), extra, day, base, listed))
        if not items and extra:
            raise ValueError("住哲云 JD02 客单列表为空但退房报表有数据")
        if hotel_identity(cookie)["hotel_code"] != os.environ["ZHUZHER_HOTEL_CODE"]:
            raise ValueError("住哲云 JD02 采集期间门店发生变化")
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    dry = parser.parse_args().dry_run
    stamp = datetime.now(TZ).replace(tzinfo=None, microsecond=0)
    if stamp.hour < 5 and not dry:
        print("SKIP [住哲云 JD02] 北京时间 05:00 后采集")
        return
    rows = fetch(stamp)
    if not dry:
        sync_guest_details(rows, os.environ["HOTEL_ID"], stamp, SOURCE, "pms_zhuzher")
    print(f"住哲云 JD02 昨日离店 {len(rows)} 位，" + ("只读验证通过" if dry else "入库完成"))


if __name__ == "__main__":
    main()
