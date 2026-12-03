"""北斗星 JL01 客房分析日报。"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.collector import now_shanghai
from bdx_pms.room_analysis import REPORT_PAGE, business_day, ratio, request_json, room_metrics
from bdx_pms.room_performance_storage import SOURCE, collection_dates, sync_mysql
from OTA采集服务.bdx_login import authenticate

REPORT_PATH = "/Report/GetRoomAnalyseByDate"


def transform(payload, day, hotel_id, hotel_name, snapshot):
    return [{
        "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE,
        "business_date": day, "room_type_name": room.name, "room_type_id": None,
        "pms_rate_room_type_id": room.code, "room_nights": room.nights, "room_revenue": room.revenue,
        "occupancy_rate": ratio(room.nights * 100, room.capacity), "adr": ratio(room.revenue, room.nights),
        "revpar": ratio(room.revenue, room.capacity), "snapshot_time": snapshot,
    } for room in room_metrics(payload, f"北斗星 JL01 {day}")]


def collect(hotel_id, hotel_code, username, password, configured_name, *, snapshot, clock=now_shanghai):
    if not (hotel_id and hotel_code and username and password):
        raise ValueError("请配置酒店 ID 及北斗星酒店编号、账号和密码")
    yesterday, last_year = collection_dates(snapshot.date())
    with requests.Session() as session:
        name = authenticate(session, hotel_code, username, password)
        if not name or (configured_name and name != configured_name):
            raise ValueError("北斗星 JL01 登录返回的酒店名称缺失或与配置不符")
        if business_day(session, hotel_code, name, report="JL01") <= yesterday:
            return None
        rows = []
        for day in (yesterday, last_year):
            payload = request_json(session, "GET", REPORT_PATH, referer=REPORT_PAGE, report="JL01",
                                   params={"currDate": day.isoformat(), "floorBuilding": ""})
            day_rows = transform(payload, day, hotel_id, name, snapshot)
            if not day_rows and day == yesterday:
                raise ValueError(f"北斗星 JL01 昨日 {day} 无有效明细")
            rows.extend(day_rows)
    if clock().date() != snapshot.date():
        raise ValueError("北斗星 JL01 采集跨过日期边界，本轮不写入")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只查询并校验，不写入数据库")
    args = parser.parse_args(argv)
    snapshot = now_shanghai().replace(microsecond=0)
    try:
        rows = collect(
            os.getenv("HOTEL_ID", "").strip(), os.getenv("BDX_PMS_HOTEL_CODE", "").strip(),
            os.getenv("BDX_PMS_USERNAME", "").strip(), os.getenv("BDX_PMS_PASSWORD", ""),
            os.getenv("BDX_PMS_HOTEL_NAME", "").strip(), snapshot=snapshot,
        )
        if rows is None:
            print("SKIP [jl01] 北斗星昨日夜审尚未完成，下轮重试。")
            return 0
        if not args.dry_run:
            sync_mysql(rows)
        for day in sorted({row["business_date"] for row in rows}, reverse=True):
            daily = [row for row in rows if row["business_date"] == day]
            print(f"北斗星 JL01 {day} {'验证' if args.dry_run else '入库'}完成："
                  f"{len(daily)} 个房型，{sum(r['room_nights'] for r in daily)} 间夜，"
                  f"房费 {sum(r['room_revenue'] for r in daily):.2f} 元")
        return 0
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"北斗星 JL01 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
