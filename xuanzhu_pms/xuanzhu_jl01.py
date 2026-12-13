"""选住新报表中心的 JL01 房型经营日报。"""

import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.room_performance_storage import collection_dates, sync_mysql
from xuanzhu_pms.report_center import report_session
from xuanzhu_pms.xuanzhu_jy01 import REPORT_PATH as JY01_PATH, report_rows
from xuanzhu_pms.xuanzhu_room_status import MAPPING_PLATFORM, SOURCE, metric, now_shanghai


REPORT_PATH = "/manager/roomTypeSaleListData"
METRICS = {
    "room_nights": "num",
    "room_revenue": "dataRoomAmount",
    "occupancy_rate": "rentPercentTotalRoom",
    "adr": "average",
    "revpar": "revPar",
}
TOTALS = ("room_nights", "room_revenue")


def room_metrics(payload, fields, totals, label, *, optional=()):
    rows = []
    summary = None
    for item in payload:
        if not isinstance(item, dict):
            raise ValueError(f"{label} 房型明细格式异常")
        name = str(item.get("roomTypeName") or "").strip()
        if name == "合计" and not item.get("roomTypeId"):
            if summary is not None:
                raise ValueError(f"{label} 返回重复合计")
            summary = {column: metric(item.get(fields[column]), fields[column]) for column in totals}
            continue
        native_id = metric(item.get("roomTypeId"), "roomTypeId", integer=True)
        if not name or native_id <= 0:
            raise ValueError(f"{label} 缺少房型名称或有效 ID")
        rows.append({
            "room_type_name": name, "pms_rate_room_type_id": str(native_id),
            **{column: None if column in optional and item.get(field) is None else metric(item.get(field), field)
               for column, field in fields.items()},
        })
    if (len({row["room_type_name"] for row in rows}) != len(rows)
            or len({row["pms_rate_room_type_id"] for row in rows}) != len(rows)):
        raise ValueError(f"{label} 返回重复房型名称或 ID")
    if payload and (summary is None or any(sum(r[column] for r in rows) != summary[column] for column in totals)):
        raise ValueError(f"{label} 房型明细与报表合计不符")
    return rows


def transform(payload, day, hotel_id, hotel_name, snapshot):
    return [{
        "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE,
        "business_date": day, "snapshot_time": snapshot, **row,
    } for row in room_metrics(payload, METRICS, TOTALS, f"选住 JL01 {day}")]


def collect(hotel_id, hotel_code, cookie, snapshot):
    yesterday, prior_year = collection_dates(snapshot.date())
    date_text = yesterday.isoformat()
    with report_session(cookie, hotel_code) as (hotel_name, query):
        daily = report_rows(query(JY01_PATH, {"begin": date_text, "end": date_text}), [yesterday])
        if daily is None:
            return None
        batch = []
        for day in (yesterday, prior_year):
            payload = query(REPORT_PATH, {"times": [day.isoformat()] * 2, "orderBy": "", "orderType": ""},
                            result_type=list)
            rows = transform(payload, day, hotel_id, hotel_name, snapshot)
            if day == yesterday:
                if not rows:
                    raise ValueError(f"选住 JL01 昨日 {day} 未返回房型明细")
                if any(sum(r[column] for r in rows) != daily[day][column] for column in TOTALS):
                    raise ValueError(f"选住 JL01 {day} 的房费或间夜与 JY01 不符")
            batch.extend(rows)
    if now_shanghai().date() != snapshot.date():
        raise ValueError("选住 JL01 采集跨日，保留上次数据")
    return batch


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只查询并核对两天的房型数据")
    args = parser.parse_args(argv)
    snapshot = now_shanghai().replace(microsecond=0)
    if snapshot.hour < 5 and not args.dry_run:
        print("SKIP [jl01] 选住 JL01 在北京时间 05:00 后采集。")
        return 0
    hotel_id = os.getenv("HOTEL_ID", "").strip()
    hotel_code = os.getenv("XUANZHU_HOTEL_CODE", "").strip()
    cookie = os.getenv("XUANZHU_COOKIE", "").strip()
    try:
        if not (hotel_id and hotel_code and cookie):
            raise ValueError("请配置酒店 ID，并在配置页登录选住 PMS")
        rows = collect(hotel_id, hotel_code, cookie, snapshot)
        if rows is None:
            print("SKIP [jl01] 选住昨日营业日尚未开放查询，下轮重试。")
            return 0
        if not args.dry_run:
            sync_mysql(rows, source=SOURCE, mapping_platform=MAPPING_PLATFORM)
        action = "验证" if args.dry_run else "入库"
        for day in collection_dates(snapshot.date()):
            daily = [row for row in rows if row["business_date"] == day]
            if daily:
                print(f"选住 JL01 {day} {action}完成，{len(daily)} 个房型，"
                      f"{sum(r['room_nights'] for r in daily)} 间夜，房费 {sum(r['room_revenue'] for r in daily):.2f} 元。")
            else:
                print(f"选住 JL01 {day} 无房型明细，保留历史记录。")
        return 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"选住 JL01 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
