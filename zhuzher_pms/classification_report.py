"""住哲云 JL11：客房类别收益分析报表（317）的近 30 日房型汇总。"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.classification_storage import report_window, sync_mysql
from bdx_pms.room_analysis import ratio
from zhuzher_pms.daily_report import SOURCE, TZ, number, report_rows, report_session

HEADER = ["房型", "房间总数", "停用房", "维修房", "可住维修房", "自用房", "免费房", "房晚",
          "出租率%", "人晚", "每房人数", "房租收入", "收入合计", "平均房价", "房均消费"]


def transform(table, base):
    if HEADER not in table:
        raise ValueError("住哲云 JL11 房型表头不匹配")
    rows = []
    for row in table[table.index(HEADER) + 1:]:
        name = row[0]
        if name == "总计":
            # 总计行省略每房人数，房租收入在第 11 列。
            totals = [sum(r[key] for r in rows) for key in ("room_count", "room_nights", "room_revenue")]
            if (len(row) != 12 or totals[0] <= 0
                    or totals != [number(row[i], "JL11") for i in (1, 7, 10)]):
                raise ValueError("住哲云 JL11 房日、间夜或房费与总计不符")
            return rows
        if len(row) != len(HEADER):
            raise ValueError(f"住哲云 JL11 {name} 指标不完整")
        rooms, nights, rate, rent, adr = (number(row[i], "JL11") for i in (1, 7, 8, 11, 13))
        if name == "哑房" and rooms == nights == rent == 0:
            continue
        if rooms < 0 or nights < 0:
            raise ValueError(f"住哲云 JL11 {name} 房日或间夜无效")
        rows.append(dict(base, room_type_name=name, room_count=rooms, room_nights=nights,
                         occupancy_rate=rate, room_revenue=rent, average_room_price=adr,
                         revpar=ratio(rent, rooms) if rooms else None,
                         overnight_room_count=None, overnight_occupancy_rate=None))
    raise ValueError("住哲云 JL11 缺少报表总计")


def fetch(stamp):
    start, end = report_window(stamp.date())
    with report_session(stamp) as (session, base):
        params = {"id": 317, "para.sdate": str(start), "para.edate": str(end)}
        table = report_rows(session, "flsyfxb", "客房类别收益分析报表", params,
                            base["hotel_name"], f"{start} 至 {end}")
        return transform(table, dict(base, snapshot_date=stamp.date(), period_start=start, period_end=end,
                                     section="summary", dimension_code="", dimension_name=""))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    dry_run = parser.parse_args().dry_run
    stamp = datetime.now(TZ).replace(tzinfo=None, microsecond=0)
    if stamp.hour < 5 and not dry_run:
        print("SKIP [住哲云 JL11] 北京时间 05:00 后采集")
        return
    rows = fetch(stamp)
    if not dry_run:
        sync_mysql(rows, source=SOURCE, mapping_platform="pms_zhuzher")
    print(f"住哲云 JL11 {rows[0]['period_start']} 至 {rows[0]['period_end']} 共 {len(rows)} 个房型，"
          + ("只读验证通过" if dry_run else "入库完成"))


if __name__ == "__main__":
    main()
