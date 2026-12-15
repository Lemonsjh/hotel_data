"""住哲云 RS01：按营业日读取收银入账明细，逐日核对经理日报。"""
import argparse
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.daily_storage import collection_dates
from bdx_pms.room_revenue_storage import has_history, sync_mysql
from zhuzher_pms.collector import SOURCE, TZ, front_desk, orders, plain, table_rows
from zhuzher_pms.daily_report import REPORT_URL, manager, number, read_table, report_session

NIGHTS = {"夜核房费": 1, "全天日租": 1, "半天日租": Decimal("0.5")}
SUBJECTS = set(NIGHTS) | {"钟点房费", "特殊房费", "房费调整", "超时房费"}
HEADER = ["收银员", "编号", "项目", "组单", "外部订单号", "客单", "渠道", "房号", "房型",
          "预订人", "入住人", "原始凭证", "消费", "结算", "发生日期", "是否分账", "备注"]


def project_ids(session):
    response = session.get(REPORT_URL + "cryParaInit.html", params={"id": 257, "type": ""},
                           timeout=20, allow_redirects=False)
    fields = re.findall(r'data-label="([^"]+)"\s+value="(\d+)" name="para.projectid"',
                        response.content.decode("utf-8"))
    projects = {name: code for name, code in fields if name in SUBJECTS}
    if response.status_code != 200 or "夜核房费" not in projects:
        raise ValueError("住哲云 RS01 未取得房费科目，请检查报表登录状态")
    return list(projects.values())


def report(session, hotel, code, path, title, **params):
    data = {"id": code, "para.trim": 0, **{"para." + k: v for k, v in params.items()}}
    response = session.post(REPORT_URL + f"JR_{path}_HTML.html", data=data, timeout=25, allow_redirects=False)
    if response.status_code != 200:
        raise RuntimeError(f"住哲云{title} HTTP {response.status_code}")
    # 保留空单元格，尤其是外部订单号，避免后续字段错位。
    rows = [[plain(cell) for cell in row] for row in table_rows(response.content.decode("utf-8"))]
    if [r[1:2] for r in rows[1:3]] != [[hotel], [title]]:
        raise ValueError(f"住哲云{title}酒店或报表不符，请核对报表会话")
    return rows


def charges(table, day, base):
    if (len(table) < 8 or table[3][1:3] != ["开始营业日：", str(day)] or table[5][1:3] != ["结束营业日：", str(day)]
            or table[6][1:-1] != HEADER):
        raise ValueError(f"住哲云 RS01 {day} 营业日或表头不符")
    rows = []
    for r in table[7:]:
        if r[1:2] == ["合计："]:
            if sum(row["room_fee"] for row in rows) != number(r[2], "RS01"):
                raise ValueError(f"住哲云 RS01 {day} 收银入账合计不符")
            return rows
        if len(r) != 19 or r[3] not in SUBJECTS or not r[8] or not (r[5] or r[6]):
            raise ValueError(f"住哲云 RS01 {day} 房费流水字段不完整")
        fee = number(r[13], "RS01")
        rows.append(dict(base, business_date=day, operator_name=r[1] or None, charge_subject=r[3],
                         group_id=r[4], order_id=r[5] or r[6], customer_source=r[7] or None,
                         room_no=r[8], room_type_name=r[9] or None, guest_name=r[11] or None,
                         room_fee=fee, room_nights=NIGHTS.get(r[3], 0) if fee > 0 else 0,
                         posted_at=r[15], account=r[6]))
    raise ValueError(f"住哲云 RS01 {day} 缺少收银入账合计")


def reconcile(rows, day, expected):
    for field, total in (("room_fee", "room_revenue"), ("room_nights", "room_nights")):
        actual = sum(r[field] for r in rows)
        if actual != expected[total]:
            raise ValueError(f"住哲云 RS01 {day} {field} 合计 {actual} 与 JY01 {expected[total]} 不符")


def add_prices(rows, table, day):
    if len(table) < 6 or table[3][1:2] != [f"营业日期：{day}"]:
        raise ValueError(f"住哲云历史房价报表日期不符 {day}")
    prices = defaultdict(set)
    for r in table[6:]:
        if len(r) == 19 and r[1] == day.strftime("%Y/%m/%d") and r[2]:
            prices[r[2], r[3], r[10]].add(tuple(r[11:14]))
    for row in rows:
        matches = prices[row["group_id"], row["room_no"], row["room_type_name"]]
        if len(matches) == 1:
            rack, price, plan = next(iter(matches))
            row.update(rack_rate=number(rack, "RS01") if rack else None,
                       room_daily_price=number(price, "RS01") if price else None, price_type=plan or None)


def account_rooms(get, group):
    html = get("addneworder.html", {"signid": group})
    block = re.search(r'id="guestList".*?</table>', html, re.S)
    if not block:
        raise ValueError("住哲云 RS01 组单详情缺少客单列表")
    rooms = defaultdict(set)
    for cells in table_rows(block[0]):
        if len(cells) >= 5 and plain(cells[4]):
            rooms[plain(cells[4])].add(plain(cells[1]))
    return rooms


def add_stays(rows, table, start, end, hotel_name):
    if len(table) < 6 or table[3][1:2] != [f"离店营业日期自：{start} 至 {end}"]:
        raise ValueError("住哲云历史离店报表日期不符")
    stays = defaultdict(set)
    for r in table[6:]:
        if len(r) == 21 and r[1]:
            stays[r[1], r[2]].add((datetime.fromisoformat(r[6]), datetime.fromisoformat(r[7])))
    # 联房可能由一个客单支付多间房。当天同客单跨房号时，不能用付款房间替代各自入住记录。
    billed = defaultdict(set)
    for row in rows:
        billed[row["group_id"], row["account"], row["business_date"]].add(row["room_no"])
    accounts = {}
    if rows:
        with front_desk() as (get, stamp, _, name):
            if name != hotel_name or stamp.date() != end:
                raise ValueError("住哲云 RS01 在住门店或日期不符")
            for r in orders(get, "order"):
                if plain(r[17]) == "在住":
                    stays[plain(r[0]), plain(r[8])].add((datetime.fromisoformat(plain(r[15])), None))
            by_group = defaultdict(set)
            for group, room in stays:
                by_group[group].add(room)
            for row in rows:
                group = row["group_id"]
                if (group and row["account"] and group not in accounts and by_group[group]
                        and len(billed[group, row["account"], row["business_date"]]) == 1
                        and by_group[group] != {row["room_no"]}):
                    accounts[group] = account_rooms(get, group)
    for row in rows:
        group = row.pop("group_id")
        rooms = accounts.get(group, {}).get(row["account"])
        if not rooms or len(billed[group, row["account"], row["business_date"]]) > 1:
            rooms = {row["room_no"]}
        if len(rooms) != 1:
            continue
        matches = stays[group, next(iter(rooms))]
        if len(matches) == 1:
            row["checkin_time"], row["checkout_time"] = next(iter(matches))


def distinguish_entries(rows):
    # 257 的“编号”是科目编号。同一写入键出现多笔时，按客单、发生时间和序号区分。
    def key(r):
        return r["order_id"], r["business_date"], r["room_no"], r["charge_subject"]

    counts = Counter(map(key, rows))
    seen = Counter()
    for row in rows:
        account, posted = row.pop("account"), row.pop("posted_at")
        if counts[key(row)] > 1:
            seen[key(row)] += 1
            row["source_payment_id"] = f"{account}:{posted}:{seen[key(row)]}"


def fetch(stamp, initialized):
    dates = collection_dates(stamp.date(), initialized)
    rows = []
    with report_session(stamp) as (session, base):
        hotel = base["hotel_name"]
        projects = project_ids(session)
        for day in dates:
            table = report(session, hotel, 257, "syrzmx", "收银入账明细报表", sdate=day, edate=day,
                           projectid=projects, writer="", workNo="", packpriceacct=0)
            daily = charges(table, day, base)
            expected, _ = manager(read_table(session, 337, day, hotel))
            reconcile(daily, day, expected)
            if daily:
                prices = report(session, hotel, 8140, "drfangjia", "历史房价报表", businessdate=day)
                add_prices(daily, prices, day)
                rows.extend(daily)
        if rows:
            stays = report(session, hotel, 239, "drlidianfordate", "历史离店报表",
                           shotelcalendar=dates[0], ehotelcalendar=stamp.date(), settler="")
            add_stays(rows, stays, dates[0], stamp.date(), hotel)
    distinguish_entries(rows)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    dry = parser.parse_args().dry_run
    stamp = datetime.now(TZ).replace(tzinfo=None, microsecond=0)
    if stamp.hour < 5 and not dry:
        print("SKIP [住哲云 RS01] 北京时间 05:00 后采集")
        return
    initialized = False
    hotel_id = os.environ["HOTEL_ID"]
    if not dry:
        from ota_mysql_writer import connect_mysql
        with connect_mysql() as db:
            initialized = has_history(db, hotel_id, source=SOURCE)
    rows = fetch(stamp, initialized)
    if not dry and rows:
        sync_mysql(rows, hotel_id, stamp, initialized=initialized, source=SOURCE, mapping_platform="pms_zhuzher")
    print(f"住哲云 RS01 {len(rows)} 条，房费 {sum(r['room_fee'] for r in rows)}，"
          f"间夜 {sum(r['room_nights'] for r in rows)}")


if __name__ == "__main__":
    main()
