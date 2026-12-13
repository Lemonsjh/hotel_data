"""选住新报表中心的 JL11 最近 30 个完整营业日房型汇总。"""

import argparse
from datetime import timedelta
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.classification_storage import report_window, sync_mysql
from xuanzhu_pms.report_center import report_session
from xuanzhu_pms.xuanzhu_jl01 import REPORT_PATH, room_metrics
from xuanzhu_pms.xuanzhu_jy01 import METRICS as DAILY_FIELDS, REPORT_PATH as JY01_PATH, report_rows
from xuanzhu_pms.xuanzhu_room_status import MAPPING_PLATFORM, SOURCE, metric, now_shanghai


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
        "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE,
        "snapshot_date": snapshot.date(), "snapshot_time": snapshot, "period_start": start, "period_end": end,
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
        if not isinstance(totals, dict):
            raise ValueError("选住 JL11 未返回同区间 JY01 合计")
        expected = {field: metric(totals.get(DAILY_FIELDS[field]), DAILY_FIELDS[field]) for field in TOTALS}
        payload = query(REPORT_PATH, {"times": [str(start), str(end)], "orderBy": "", "orderType": ""},
                        result_type=list)
    rows = transform(payload, hotel_id, hotel_name, snapshot)
    if not rows:
        raise ValueError("选住 JL11 未返回房型汇总，保留旧快照")
    if any(sum(row[field] for row in rows) != expected[field] for field in TOTALS):
        raise ValueError("选住 JL11 的房日、间夜或房费与同区间 JY01 不符，保留旧快照")
    if now_shanghai().date() != snapshot.date():
        raise ValueError("选住 JL11 采集跨日，保留旧快照")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只查询并核对房型汇总")
    args = parser.parse_args(argv)
    snapshot = now_shanghai().replace(microsecond=0)
    if snapshot.hour < 5 and not args.dry_run:
        print("SKIP [jl11] 选住 JL11 在北京时间 05:00 后采集。")
        return 0
    hotel_id = os.getenv("HOTEL_ID", "").strip()
    hotel_code = os.getenv("XUANZHU_HOTEL_CODE", "").strip()
    cookie = os.getenv("XUANZHU_COOKIE", "").strip()
    try:
        if not (hotel_id and hotel_code and cookie):
            raise ValueError("请配置酒店 ID，并在配置页登录选住 PMS")
        rows = collect(hotel_id, hotel_code, cookie, snapshot)
        if rows is None:
            print("SKIP [jl11] 选住昨日营业日尚未开放查询，下轮重试。")
            return 0
        if not args.dry_run:
            sync_mysql(rows, source=SOURCE, mapping_platform=MAPPING_PLATFORM)
        start, end = report_window(snapshot.date())
        action = "验证" if args.dry_run else "入库"
        print(f"选住 JL11 {start} 至 {end} {action}完成，{len(rows)} 个房型，"
              f"{sum(r['room_count'] for r in rows)} 房日，{sum(r['room_nights'] for r in rows)} 间夜，"
              f"房费 {sum(r['room_revenue'] for r in rows):.2f} 元。")
        return 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"选住 JL11 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
