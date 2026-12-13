"""选住综合统计日报表的全店营业指标。"""

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xuanzhu_pms.common import SOURCE, batch, check, metric, now_shanghai, run
from bdx_pms.daily_storage import DIMENSION, collection_dates, has_history, sync_mysql
from xuanzhu_pms.report_center import report_session

REPORT_PATH = "/business-day-report/detail/complex-report"
METRICS = dict(room_count="totalRooms", room_nights="totalRents", room_revenue="totalRoomFee",
               occupancy_rate="rentPerTotal", adr="avgFee", revpar="revPar")

def metrics(row):
    return {key: metric(str(row.get(field)).strip().removesuffix("%"), field, integer=key == "room_count")
            for key, field in METRICS.items()}

def report_rows(payload, dates):
    latest = payload.get("maxDate")
    check(latest, "选住 JY01 未返回可查询的最近营业日")
    if date.fromisoformat(latest) < dates[-1]:
        return None
    first, last = dates[0].isoformat(), dates[-1].isoformat()
    rows = payload.get("list")
    if (payload.get("begin"), payload.get("end")) != (first, last) or not isinstance(rows, list):
        raise ValueError("选住 JY01 报表返回的营业日范围与查询不符")
    by_day = {}
    for row in rows:
        check(isinstance(row, dict) and isinstance(row.get('reportDate'), str), "选住 JY01 明细缺少营业日")
        day = date.fromisoformat(row["reportDate"])
        check(day not in by_day, f"选住 JY01 营业日 {day} 重复")
        by_day[day] = metrics(row)
    if by_day.keys() != set(dates):
        raise ValueError(f"选住 JY01 查询区间 {dates[0]} 至 {dates[-1]} 应有 {len(dates)} 天，实际 {len(by_day)} 天或日期不符")
    return by_day

def execute(hotel_id, code, cookie, snapshot, dry, initialized):
    dates = collection_dates(snapshot.date(), initialized)
    with report_session(cookie, code) as (hotel_name, query):
        report = report_rows(query(REPORT_PATH, {"begin": str(dates[0]), "end": str(dates[-1])}), dates)
    if report is None:
        return None
    check(now_shanghai().date() == snapshot.date(), "选住 JY01 采集跨日，保留上次数据")
    base = dict(batch(hotel_id, hotel_name, snapshot), dimension_type=DIMENSION, dimension_name=DIMENSION)
    rows = [dict(base, business_date=day, **report[day]) for day in dates]
    if not dry:
        sync_mysql(rows, source=SOURCE)
    latest = rows[-1]
    return (f"{dates[0]} 至 {dates[-1]} {len(rows)} 天。"
          f"昨日总房 {latest['room_count']}、间夜 {latest['room_nights']}、房费 {latest['room_revenue']:.2f} 元，"
          f"出租率 {latest['occupancy_rate']}%、ADR {latest['adr']:.2f}、RevPAR {latest['revpar']:.2f}。")

def main(argv=None):
    return run("jy01", argv, now_shanghai, execute, has_history)

if __name__ == "__main__":
    raise SystemExit(main())
