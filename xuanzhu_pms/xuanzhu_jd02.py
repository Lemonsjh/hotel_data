"""选住 JD02：收银台实际退房单关联新报表中心的入住人。"""
import argparse
from datetime import datetime, timedelta
from decimal import Decimal
from html import unescape
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from OTA采集服务.pms_guest_storage import sync_guest_details
from xuanzhu_pms.report_center import report_session
from xuanzhu_pms.xuanzhu_room_status import CASHIER, MAPPING_PLATFORM, SOURCE, cashier_session, now_shanghai, request

GUEST_LIST = CASHIER + "/cashier/do/guestList/index"
GUEST_REPORT = "/reception/getGuestCheckinReport"
PAGE_SIZE = 50
DAY = timedelta(days=1)


def cell(value):
    return unescape(re.sub(r"<[^>]+>", "", value)).strip()


def cashier_page(html, page, status="已退房"):
    count = re.search(rf'{status}\s*<span class="optCount">(\d+)</span>', html)
    headers = [cell(h) for h in re.findall(r"<th\b[^>]*>(.*?)</th>", html, re.S)]
    valid_page = f'name="pageNo" value="{page}"' in html or (
        status == "在住" and page == 1 and 'name="pageNo" value=""' in html)
    if not count or not valid_page or "退房时间" not in headers:
        raise ValueError(f"选住未返回有效的{status}列表")
    records = []
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.S):
        fields = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.S)
        if not fields:
            continue
        row = dict(zip(headers, fields))
        match = re.search(r"showCheckTransIdAndBookNos\('([^']+)'\)", row.get("入住单号", ""))
        state = cell(row["状态"]).split()
        allowed = ("在住", "今日在住") if status == "在住" else ("已退房",)
        if not match or not state or state[0] not in allowed:
            raise ValueError("选住宾客状态或入住单号异常")
        guest = re.search(r"openPersonHome\((\d+)\)", row["入住人"])
        fields = {k: cell(v) for k, v in row.items()}
        fields["guestId"] = guest[1] if guest else None
        records.append((match[1], fields))
    total = int(count[1])
    if len(records) != min(PAGE_SIZE, total - (page - 1) * PAGE_SIZE):
        raise ValueError(f"选住收银台{status}分页不完整")
    return total, records


def departures(session, day):
    # 页面日期条件按预离时间过滤，改按实际退房时间倒序，读到昨日之前即停。
    orders = {}
    previous = datetime.max
    page = 1
    while True:
        params = dict(type=1, dateType=99, sortField="handle_time", sortType="DESC",
                      pageNo=page, pageSize=PAGE_SIZE)
        response = request(session, "GET", GUEST_LIST, params=params, allow_redirects=False)
        total, records = cashier_page(response.text, page)
        for order, row in records:
            left = datetime.fromisoformat(row["退房时间"])
            if left > previous or order in orders:
                raise ValueError("选住 JD02 退房分页重复或排序异常")
            previous = left
            if left.date() == day:
                arrived = datetime.fromisoformat(row["入住时间"])
                if arrived > left:
                    raise ValueError("选住 JD02 入住时间晚于实际退房时间")
                price = row["首晚房费"].replace(",", "")
                orders[order] = dict(customer_id=row["guestId"], customer_name=row["入住人"],
                                     customer_mobile=row["手机号码"], guest_source=row["宾客类型"],
                                     arrival_time=arrived, departure_time=left, room_number=row["房号"],
                                     room_type_name=row["房型"], order_source=row["预定来源"],
                                     checkin_type=row["入住类型"], room_price=Decimal(price) if price else None)
        if previous.date() < day or page * PAGE_SIZE >= total:
            return orders
        page += 1


def guest_pages(query, start, end, shop_id):
    page = 1
    received = 0
    while True:
        params = dict(startTime=str(start), endTime=str(end), pageNo=page, pageSize=100)
        data = query(GUEST_REPORT, params, require_shop_id=False)
        if data["pageNo"] != page or not isinstance(data["data"], list):
            raise ValueError("选住 JD02 入住人分页异常")
        for guest in data["data"]:
            if str(guest["shopId"]) != shop_id:
                raise ValueError("选住 JD02 入住人明细门店不符")
            received += 1
            yield guest
        if page >= data["pageCount"]:
            if received != data["recordCount"]:
                raise ValueError("选住 JD02 入住人明细不完整")
            return
        page += 1


def build_rows(orders, guests, hotel_id, hotel_name, snapshot):
    latest = {}
    for item in guests:
        order = str(item["checkTransId"])
        if order not in orders:
            continue
        guest_id = str(item.get("guestId") or "").strip()
        if not guest_id:
            raise ValueError("选住 JD02 缺少入住人 ID")
        key = order, guest_id
        if key not in latest or item["reportDate"] > latest[key]["reportDate"]:
            latest[key] = item
    # 短住退房可能未进入夜审报表。仅在整单缺失时使用收银台明确登记的客人。
    missing = orders.keys() - {order for order, _ in latest}
    for order in missing:
        row = orders[order]
        if not row["customer_id"] or not row["customer_name"]:
            raise ValueError("选住 JD02 退房单缺少可识别的入住人，保留旧数据")
        latest[order, row["customer_id"]] = {
            "guestName": row["customer_name"], "phone": row["customer_mobile"], "guestTypeName": row["guest_source"],
        }
    if missing:
        print(f"选住 JD02 有 {len(missing)} 张退房单未列入入住人报表，仅保留收银台登记客人。")
    rows = []
    for (order, guest_id), guest in latest.items():
        rows.append({
            **orders[order], "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE,
            "business_date": snapshot.date() - DAY, "snapshot_time": snapshot, "checkin_status": "已退房",
            "order_id": order, "main_checkin_id": order, "customer_id": guest_id,
            "customer_name": guest.get("guestName"), "customer_mobile": guest.get("phone"),
            "id_card_number": guest.get("cardNo"), "guest_source": guest.get("guestTypeName"),
            "order_memo": guest.get("remark"),
        })
    return rows


def collect(hotel_id, hotel_code, cookie, snapshot):
    day = snapshot.date() - DAY
    with cashier_session(cookie, hotel_code) as (session, hotel_name, shop_id):
        orders = departures(session, day)
    if not orders:
        return []
    # 入住人按营业日出表，凌晨入住可能归入前一天。跨日续住按入住单和客人去重。
    start = min(row["arrival_time"].date() for row in orders.values()) - DAY
    with report_session(cookie, hotel_code) as (_, query):
        guests = (guest for offset in range(0, (day - start).days + 1, 30)
                  for guest in guest_pages(query, start + DAY * offset, min(start + DAY * (offset + 29), day), shop_id))
        return build_rows(orders, guests, hotel_id, hotel_name, snapshot)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只核对，不写入数据库")
    args = parser.parse_args(argv)
    snapshot = now_shanghai().replace(microsecond=0)
    if snapshot.hour < 5 and not args.dry_run:
        print("SKIP [jd02] 选住 JD02 在北京时间 05:00 后采集。")
        return 0
    hotel_id = os.getenv("HOTEL_ID", "").strip()
    code = os.getenv("XUANZHU_HOTEL_CODE", "").strip()
    cookie = os.getenv("XUANZHU_COOKIE", "").strip()
    try:
        if not (hotel_id and code and cookie):
            raise ValueError("请配置酒店 ID 并登录选住 PMS")
        rows = collect(hotel_id, code, cookie, snapshot)
        if now_shanghai().date() != snapshot.date():
            raise ValueError("选住 JD02 采集跨日，保留旧数据")
        if not args.dry_run:
            sync_guest_details(rows, hotel_id, snapshot, SOURCE, MAPPING_PLATFORM)
        print(f"选住 JD02 {snapshot.date() - DAY} {'验证' if args.dry_run else '入库'}完成，"
              f"{len({r['order_id'] for r in rows})} 张退房单，{len(rows)} 位客人。")
        return 0
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"选住 JD02 采集失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
