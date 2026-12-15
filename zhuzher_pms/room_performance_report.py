"""住哲云 JL01：按营业日读取客房类别收益时段分析报表（331）。"""
import argparse
import os
import sys
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.room_performance_storage import sync_mysql
from zhuzher_pms.collector import SOURCE, TZ, room_types
from zhuzher_pms.daily_report import manager, number, read_table, report_rows, report_session
from zhuzher_pms.manual_login import HOME_URL, LOGIN_URL

TITLE = "客房类别收益时段分析报表"


def transform(table, day, base, ids, expected):
    header = next((r for r in table if r[0] == "房型"), [])
    marker = ["营业日期", str(day)]
    if marker not in table or not header:
        raise ValueError(f"住哲云 JL01 {day} 未返回营业日或房型表头")
    rows = []
    seen = set()
    count = 0
    for row in table[table.index(marker) + 1:]:
        name = row[0]
        if name == "总计":
            # 合计行省略每房人数、均价和房均消费，最后两列是房租收入和收入合计。
            totals = count, sum(r["room_nights"] for r in rows), sum(r["room_revenue"] for r in rows)
            if (not rows or len(row) != 12 or totals != tuple(number(row[i]) for i in (1, 7, 10))
                    or totals != (expected["room_count"], expected["room_nights"], expected["room_revenue"])):
                raise ValueError(f"住哲云 JL01 {day} 总房、间夜或房费与报表合计或 JY01 不符")
            return rows
        if len(row) != len(header) or name in seen:
            raise ValueError(f"住哲云 JL01 {day} 房型重复或列不完整")
        seen.add(name)
        values = dict(zip(header, row))
        rooms, nights, rent, rate, adr = (number(values[k]) for k in
                                         ("房间总数", "房晚", "房租收入", "出租率%", "平均房价"))
        if name == "哑房" and rooms == nights == rent == 0:
            continue
        if name not in ids:
            raise ValueError(f"住哲云 JL01 {day} 房型 {name} 未匹配到 PMS 房型编号")
        count += rooms
        rows.append(dict(base, business_date=day, room_type_name=name, pms_rate_room_type_id=ids[name],
                         room_nights=nights, room_revenue=rent, occupancy_rate=rate, adr=adr,
                         revpar=(adr * rate / 100).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)))
    raise ValueError(f"住哲云 JL01 {day} 缺少报表合计")


def fetch(stamp):
    day = stamp.date() - timedelta(days=1)
    with report_session(stamp) as (session, base):
        response = requests.get(LOGIN_URL + "houseType.html", timeout=15, allow_redirects=False,
                                headers={"Cookie": os.environ["ZHUZHER_COOKIE"], "Referer": HOME_URL})
        ids = room_types(response.content.decode("utf-8") if response.status_code == 200 else "")
        params = {"id": 331, "para.sdate": str(day), "para.edate": str(day)}
        table = report_rows(session, "kflbsysdfx", TITLE, params, base["hotel_name"], f"{day} 至 {day}")
        expected, _ = manager(read_table(session, 337, day, base["hotel_name"]))
        return transform(table, day, base, ids, expected)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    stamp = datetime.now(TZ).replace(tzinfo=None, microsecond=0)
    if stamp.hour < 5 and not args.dry_run:
        print("SKIP [住哲云 JL01] 北京时间 05:00 后采集")
        return
    rows = fetch(stamp)
    if not args.dry_run:
        sync_mysql(rows, source=SOURCE, mapping_platform="pms_zhuzher")
    print(f"住哲云 JL01 共 {len(rows)} 行，" + ("只读验证通过" if args.dry_run else "入库完成"))


if __name__ == "__main__":
    main()
