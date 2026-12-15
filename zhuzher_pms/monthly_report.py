"""住哲云 JY03：管理层日报的本月累计及去年当月。"""
import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.monthly_report import collection_cutoffs, month_end
from bdx_pms.monthly_storage import DIMENSION, has_history, sync_mysql
from zhuzher_pms.daily_report import SOURCE, TZ, number, report_rows, report_session

FIELDS = {"客房总数": "room_count", "房晚数": "room_nights", "房租收入": "room_revenue",
          "出租率%": "occupancy_rate", "平均房价": "adr", "RevPAR": "revpar", "维修房数": "maintain_rooms"}


def read_month(session, day, name):
    rows = report_rows(session, "glcrb", "管理层日报表", {"id": 353, "para.hotelcalendar": str(day)}, name, day)
    header = ["项目", "当日", "本月累计", "本年累计", "去年当日", "去年当月", "去年累计"]
    if header not in rows[:8]:
        raise ValueError("住哲云 JY03 月累计列不匹配")
    fields = {}
    for row in rows:
        if row[0] in FIELDS:
            key = FIELDS[row[0]]
            if len(row) != len(header) or key in fields:
                raise ValueError(f"住哲云 JY03 {day} {row[0]} 列不完整或重复")
            fields[key] = row
    if len(fields) != len(FIELDS):
        raise ValueError(f"住哲云 JY03 {day} 缺少月度指标")
    return fields


def metrics(fields, column, day):
    values = {key: number(row[column], "JY03") for key, row in fields.items()}
    if not any(values.values()):
        return None
    for key in ("room_count", "maintain_rooms"):
        value = values[key]
        if value < 0 or value != int(value):
            raise ValueError(f"住哲云 JY03 {day} {key} 房量无效")
        values[key] = int(value)
    if not values["room_count"] or values["room_nights"] < 0:
        raise ValueError(f"住哲云 JY03 {day} 总房日或间夜无效")
    return dict(period_month=day.strftime("%Y-%m"), dimension_type=DIMENSION, dimension_name=DIMENSION, **values)


def periods(today, initialized):
    # 月初结算上月；元旦尚无本年完整营业日，只处理上年十二月及同期。
    dates = collection_cutoffs(today, initialized, anchor_on_yesterday=True)
    half = len(dates) // 2
    prior = dict(zip(dates[half:], dates[:half]))
    latest = dates[-1]
    if initialized or latest.year != today.year:
        return [(latest, prior[latest])]
    days = [month_end(today.replace(month=m, day=1)) for m in range(1, latest.month)]
    return [(day, prior.get(day)) for day in [*days, latest]]


def fetch(stamp, initialized):
    rows = []
    with report_session(stamp) as (session, base):
        name = base["hotel_name"]
        for day, prior in periods(stamp.date(), initialized):
            fields = read_month(session, day, name)
            current = metrics(fields, 2, day)
            if not current:
                raise ValueError(f"住哲云 JY03 {day} 本月累计为空，保留原数据")
            rows.append(dict(base, **current))
            if prior is None:
                continue
            # 闰年二月月末相差一天时，单查去年实际月末。
            previous = (metrics(fields, 5, prior) if day.day == prior.day else
                        metrics(read_month(session, prior, name), 2, prior))
            if previous:
                rows.append(dict(base, **previous))
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    dry_run = parser.parse_args().dry_run
    stamp = datetime.now(TZ).replace(tzinfo=None, microsecond=0)
    if stamp.hour < 5 and not dry_run:
        print("SKIP [住哲云 JY03] 北京时间 05:00 后采集")
        return
    initialized = False
    if not dry_run:
        from ota_mysql_writer import connect_mysql
        with connect_mysql() as connection:
            initialized = has_history(connection, os.environ["HOTEL_ID"], source=SOURCE)
    rows = fetch(stamp, initialized)
    if not dry_run:
        sync_mysql(rows, source=SOURCE)
    print("住哲云 JY03", "只读验证通过" if dry_run else "入库完成", [r["period_month"] for r in rows])


if __name__ == "__main__":
    main()
