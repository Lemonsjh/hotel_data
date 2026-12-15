"""住哲云 JY01：经理日报 S01 提供总计和渠道，管理层日报补空房与 RevPAR。"""
import argparse
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.daily_storage import COLUMNS, DIMENSION, RETENTION_DAYS, TABLE, collection_dates, has_history
from bdx_pms.report_storage import batch_identity, insert_rows, transaction
from zhuzher_pms.collector import SOURCE, TZ, plain, table_rows
from zhuzher_pms.manual_login import REPORT_URL, hotel_identity

SECTIONS = {"房费收入分析": "room_revenue", "房晚数分析": "room_nights",
            "平均房价分析": "adr", "出租率分析": "occupancy_rate"}
CHANNEL = "渠道"


def number(value, report="JY01"):
    try:
        result = Decimal(value.replace(",", "").removesuffix("%"))
    except InvalidOperation:
        raise ValueError(f"住哲云 {report} 指标不是数字") from None
    if not result.is_finite():
        raise ValueError(f"住哲云 {report} 指标无效")
    return result


def report_rows(session, page, title, params, name, period):
    response = session.post(REPORT_URL + f"JR_{page}_HTML.html",
                            data={**params, "para.trim": 0},
                            timeout=25, allow_redirects=False)
    if response.status_code != 200:
        raise RuntimeError(f"住哲云{title} HTTP {response.status_code}，请检查报表登录状态")
    rows = [[text for cell in row if (text := plain(cell))]
            for row in table_rows(response.content.decode("utf-8"))]
    rows = [row for row in rows if row]
    if rows[:2] != [[name], [title]] or [f"营业日期：{period}"] not in rows[:5]:
        raise ValueError(f"住哲云{title}未返回对应酒店及营业日 {period}，请核对报表登录状态和夜审")
    return rows


def read_table(session, report, day, name):
    page, title = {337: ("managerdailyreport", "经理日报表"), 353: ("glcrb", "管理层日报表")}[report]
    rows = report_rows(session, page, title, {"id": report, "para.hotelcalendar": str(day)}, name, day)
    header = "今日发生 TODAY" if report == 337 else "当日"
    for index, row in enumerate(rows[:8]):
        if row[1:2] == [header]:
            return rows[index + 1:]
    raise ValueError(f"住哲云{title}缺少当日列")


def manager(rows):
    totals, channels = {}, {}
    field = None
    for row in rows:
        label = row[0]
        if label in SECTIONS:
            field = SECTIONS[label]
        elif field:
            if len(row) != 7:
                raise ValueError(f"住哲云 S01 {label} 数据列不完整")
            value = number(row[1])
            if label.rstrip("：:") == "小计":
                totals[field] = value
                field = None
            else:
                metrics = channels.setdefault(label, {})
                if field in metrics:
                    raise ValueError(f"住哲云 S01 渠道 {label} 重复")
                metrics[field] = value
        elif label == "客房总数" and len(row) == 7:
            totals["room_count"] = number(row[1])
    keys = set(SECTIONS.values())
    # S01 的“哑房”仅列房费、均价，不提供房晚和出租率。
    if (totals.keys() != keys | {"room_count"} or totals["room_count"] <= 0
            or not channels or any(row.keys() != keys for name, row in channels.items() if name != "哑房")):
        raise ValueError("住哲云 S01 全店或渠道指标不完整")
    for key in ("room_revenue", "room_nights"):
        if sum(row[key] for row in channels.values() if key in row) != totals[key]:
            raise ValueError(f"住哲云 S01 渠道合计与全店 {key} 不符")
    return totals, channels


def daily_rows(primary, supplement, day, base):
    totals, channels = manager(primary)
    fields = {r[0]: r[1] for r in supplement if len(r) == 7}
    for key, label in (("room_count", "客房总数"), ("room_revenue", "房租收入"), ("room_nights", "房晚数")):
        if label not in fields or number(fields[label]) != totals[key]:
            raise ValueError(f"住哲云 {day} 两份日报的{label}不一致")
    totals["revpar"] = number(fields["RevPAR"])
    totals["remaining_rooms"] = number(fields["空房数(不含维修、停用房)"])
    for key in ("room_count", "remaining_rooms"):
        if totals[key] < 0 or totals[key] != int(totals[key]):
            raise ValueError(f"住哲云 {key} 房量无效")
        totals[key] = int(totals[key])
    yield dict(base, business_date=day, dimension_type=DIMENSION, dimension_name=DIMENSION, **totals)
    for name, values in channels.items():
        yield dict(base, business_date=day, dimension_type=CHANNEL, dimension_name=name, **values)


def sync_mysql(rows, dates, connection=None):
    hotel, stamp = batch_identity(rows, SOURCE, "JY01")
    days = [r["business_date"] for r in rows if r["dimension_type"] == DIMENSION]
    if not dates or sorted(days) != dates or {r["business_date"] for r in rows} != set(dates):
        raise ValueError("住哲云 JY01 营业日不完整")
    scope = "hotel_id=%s AND source_platform=%s AND dimension_type IN (%s,%s)"
    args = (hotel, SOURCE, DIMENSION, CHANNEL)
    window = scope + " AND business_date BETWEEN %s AND %s"
    bounds = (*args, dates[0], dates[-1])
    with transaction(connection) as cur:
        cur.execute(f"SELECT 1 FROM {TABLE} WHERE {window} AND snapshot_time>%s LIMIT 1 FOR UPDATE",
                    (*bounds, stamp))
        if cur.fetchone():
            raise ValueError("住哲云 JY01 已有更新批次")
        cur.execute(f"DELETE FROM {TABLE} WHERE {window}", bounds)
        insert_rows(cur, TABLE, COLUMNS, rows)
        cutoff = stamp.date() - timedelta(days=RETENTION_DAYS - 1)
        cur.execute(f"DELETE FROM {TABLE} WHERE {scope} AND business_date<%s", (*args, cutoff))


@contextmanager
def report_session(stamp):
    cookie = os.environ.get("ZHUZHER_REPORT_COOKIE")
    if not cookie:
        raise RuntimeError("住哲云缺少报表会话，请在配置页切换账号重新登录")
    hotel = hotel_identity(os.environ["ZHUZHER_COOKIE"])
    if hotel["hotel_code"] != os.environ["ZHUZHER_HOTEL_CODE"]:
        raise ValueError("住哲云门店编号与配置不一致")
    base = dict(hotel_id=os.environ["HOTEL_ID"], hotel_name=hotel["hotel_name"],
                source_platform=SOURCE, snapshot_time=stamp)
    with requests.Session() as session:
        session.headers.update(Cookie=cookie, Referer=REPORT_URL + "creportCenter.html")
        yield session, base
    if datetime.now(TZ).date() != stamp.date():
        raise ValueError("住哲云日报采集跨日，保留原数据")



def fetch(stamp, dates):
    rows = []
    with report_session(stamp) as (session, base):
        for day in dates:
            primary = read_table(session, 337, day, base["hotel_name"])
            supplement = read_table(session, 353, day, base["hotel_name"])
            rows.extend(daily_rows(primary, supplement, day, base))
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    stamp = datetime.now(TZ).replace(tzinfo=None, microsecond=0)
    if stamp.hour < 5 and not args.dry_run:
        print("SKIP [住哲云 JY01] 北京时间 05:00 后采集")
        return
    initialized = False
    if not args.dry_run:
        from ota_mysql_writer import connect_mysql
        with connect_mysql() as connection:
            initialized = has_history(connection, os.environ["HOTEL_ID"], source=SOURCE)
    dates = collection_dates(stamp.date(), initialized)
    rows = fetch(stamp, dates)
    if not args.dry_run:
        sync_mysql(rows, dates)
    print(f"住哲云 JY01 {dates[0]} 至 {dates[-1]} 共 {len(rows)} 行，"
          + ("只读验证通过" if args.dry_run else "入库完成"))


if __name__ == "__main__":
    main()
