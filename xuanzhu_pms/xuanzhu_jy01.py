"""选住综合统计日报表的全店营业指标。"""

import argparse
import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.daily_storage import DIMENSION, collection_dates, has_history, sync_mysql
from xuanzhu_pms.report_center import fetch_report
from xuanzhu_pms.xuanzhu_room_status import SOURCE, metric, now_shanghai


REPORT_PATH = "/business-day-report/detail/complex-report"
METRICS = {
    "room_count": "totalRooms",
    "room_nights": "totalRents",
    "room_revenue": "totalRoomFee",
    "occupancy_rate": "rentPerTotal",
    "adr": "avgFee",
    "revpar": "revPar",
}


def report_rows(payload, dates):
    latest = payload.get("maxDate")
    if not latest:
        raise ValueError("选住 JY01 未返回可查询的最近营业日")
    if date.fromisoformat(latest) < dates[-1]:
        return None
    first, last = dates[0].isoformat(), dates[-1].isoformat()
    rows = payload.get("list")
    if (payload.get("begin"), payload.get("end")) != (first, last) or not isinstance(rows, list):
        raise ValueError("选住 JY01 报表返回的营业日范围与查询不符")
    by_day = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("reportDate"), str):
            raise ValueError("选住 JY01 明细缺少营业日")
        day = date.fromisoformat(row["reportDate"])
        if day in by_day:
            raise ValueError(f"选住 JY01 营业日 {day} 重复")
        by_day[day] = {
            column: metric(str(row.get(field)).strip().removesuffix("%"), field, integer=column == "room_count")
            for column, field in METRICS.items()
        }
    if by_day.keys() != set(dates):
        raise ValueError(f"选住 JY01 查询区间 {dates[0]} 至 {dates[-1]} 应有 {len(dates)} 天，实际 {len(by_day)} 天或日期不符")
    return by_day


def fetch_daily(cookie, hotel_code, dates):
    hotel_name, payload = fetch_report(cookie, hotel_code, REPORT_PATH,
                                       {"begin": dates[0].isoformat(), "end": dates[-1].isoformat()})
    return hotel_name, report_rows(payload, dates)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只读验证首次 30 天")
    mode.add_argument("--dry-run-yesterday", action="store_true", help="只读验证昨日")
    args = parser.parse_args(argv)
    dry_run = args.dry_run or args.dry_run_yesterday
    snapshot = now_shanghai().replace(microsecond=0)
    if snapshot.hour < 5 and not dry_run:
        print("SKIP [jy01] 选住 JY01 在北京时间 05:00 后采集。")
        return 0
    hotel_id = os.getenv("HOTEL_ID", "").strip()
    hotel_code = os.getenv("XUANZHU_HOTEL_CODE", "").strip()
    cookie = os.getenv("XUANZHU_COOKIE", "").strip()
    try:
        if not (hotel_id and hotel_code and cookie):
            raise ValueError("请配置酒店 ID，并在配置页登录选住 PMS")
        initialized = args.dry_run_yesterday
        if not dry_run:
            from ota_mysql_writer import connect_mysql

            with connect_mysql() as connection:
                initialized = has_history(connection, hotel_id, source=SOURCE)
        dates = collection_dates(snapshot.date(), initialized)
        hotel_name, report = fetch_daily(cookie, hotel_code, dates)
        if report is None:
            print("SKIP [jy01] 选住昨日营业日尚未开放查询，下轮重试。")
            return 0
        if now_shanghai().date() != snapshot.date():
            raise ValueError("选住 JY01 采集跨日，保留上次数据")
        rows = [{
            "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE,
            "business_date": day, "dimension_type": DIMENSION, "dimension_name": DIMENSION,
            "snapshot_time": snapshot, **report[day],
        } for day in dates]
        if not dry_run:
            sync_mysql(rows, source=SOURCE)
        latest = rows[-1]
        action = "验证" if dry_run else "入库"
        print(f"选住 JY01 {dates[0]} 至 {dates[-1]} {action}完成，{len(rows)} 天。"
              f"昨日总房 {latest['room_count']}、间夜 {latest['room_nights']}、房费 {latest['room_revenue']:.2f} 元，"
              f"出租率 {latest['occupancy_rate']}%、ADR {latest['adr']:.2f}、RevPAR {latest['revpar']:.2f}。")
        return 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"选住 JY01 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
