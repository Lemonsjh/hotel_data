"""选住新报表中心的 JL11 最近 30 个完整营业日房型汇总。"""

from datetime import timedelta
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xuanzhu_pms.common import MAPPING_PLATFORM, SOURCE, batch, check, metric, now_shanghai, run
from bdx_pms.classification_storage import report_window, sync_mysql
from xuanzhu_pms.report_center import report_session
from xuanzhu_pms.xuanzhu_jl01 import room_report, room_metrics
from xuanzhu_pms.xuanzhu_jy01 import METRICS as DAILY_FIELDS, REPORT_PATH as JY01_PATH, report_rows

FIELDS = {
    "room_count": "totalRoomNum", "room_nights": "num", "room_revenue": "dataRoomAmount",
    "occupancy_rate": "rentPercentTotalRoom", "average_room_price": "average", "revpar": "revPar",
    "overnight_room_count": "overnightNum", "overnight_occupancy_rate": "overnightRentTotalPercent",
}
TOTALS = ("room_count", "room_nights", "room_revenue")
OPTIONAL = ("overnight_room_count", "overnight_occupancy_rate")

def transform(payload, hotel_id, hotel_name, snapshot):
    start, end = report_window(snapshot.date())
    metrics = room_metrics(payload, FIELDS, TOTALS, f"选住 JL11 {start} 至 {end}", optional=OPTIONAL)
    return [{
        **batch(hotel_id, hotel_name, snapshot),
        "snapshot_date": snapshot.date(), "period_start": start, "period_end": end,
        "section": "summary", "room_type_id": None, "dimension_code": "", "dimension_name": "",
        "room_type_name": row["room_type_name"], **{field: row[field] for field in FIELDS},
    } for row in metrics]

def collect(hotel_id, hotel_code, cookie, snapshot):
    start, end = report_window(snapshot.date())
    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    with report_session(cookie, hotel_code) as (hotel_name, query):
        daily = query(JY01_PATH, {"begin": str(start), "end": str(end)})
        if report_rows(daily, days) is None:
            return None
        totals = daily.get("total")
        check(isinstance(totals, dict), "选住 JL11 未返回同区间 JY01 合计")
        expected = {field: metric(totals.get(DAILY_FIELDS[field]), DAILY_FIELDS[field]) for field in TOTALS}
        payload = room_report(query, start, end)
    rows = transform(payload, hotel_id, hotel_name, snapshot)
    check(rows, "选住 JL11 未返回房型汇总，保留旧快照")
    if any(sum(row[field] for row in rows) != expected[field] for field in TOTALS):
        raise ValueError("选住 JL11 的房日、间夜或房费与同区间 JY01 不符，保留旧快照")
    check(now_shanghai().date() == snapshot.date(), "选住 JL11 采集跨日，保留旧快照")
    return rows

def execute(hotel_id, code, cookie, snapshot, dry):
    rows = collect(hotel_id, code, cookie, snapshot)
    if rows is None:
        return None
    if not dry:
        sync_mysql(rows, source=SOURCE, mapping_platform=MAPPING_PLATFORM)
    start, end = report_window(snapshot.date())
    return (f"{start} 至 {end} {len(rows)} 个房型，"
          f"{sum(r['room_count'] for r in rows)} 房日，{sum(r['room_nights'] for r in rows)} 间夜，"
          f"房费 {sum(r['room_revenue'] for r in rows):.2f} 元。")

def main(argv=None):
    return run("jl11", argv, now_shanghai, execute)

if __name__ == "__main__":
    raise SystemExit(main())
