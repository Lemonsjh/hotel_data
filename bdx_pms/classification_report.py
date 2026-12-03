"""北斗星 JL11 最近 30 个完整营业日的房型汇总。"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.classification_storage import report_window, sync_mysql
from bdx_pms.collector import now_shanghai
from bdx_pms.room_analysis import REPORT_PAGE, business_day, ratio, request_json, room_metrics
from bdx_pms.storage import SOURCE
from OTA采集服务.bdx_login import authenticate

REPORT_PATH = "/Report/GetRoomAnalyseByDateRange"


def transform(payload, hotel_id, hotel_name, snapshot):
    start, end = report_window(snapshot.date())
    return [{
        "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE,
        "snapshot_date": snapshot.date(), "period_start": start, "period_end": end, "snapshot_time": snapshot,
        "section": "summary", "room_type_id": None, "room_type_name": room.name, "dimension_code": "", "dimension_name": "",
        "room_count": room.capacity, "room_nights": room.nights, "room_revenue": room.revenue,
        "occupancy_rate": ratio(room.nights * 100, room.capacity),
        "average_room_price": ratio(room.revenue, room.nights), "revpar": ratio(room.revenue, room.capacity),
        "overnight_room_count": None, "overnight_occupancy_rate": None,
    } for room in room_metrics(payload, f"北斗星 JL11 {start} 至 {end}")]


def collect(hotel_id, hotel_code, username, password, configured_name, *, snapshot, clock=now_shanghai):
    if not (hotel_id and hotel_code and username and password):
        raise ValueError("请配置酒店 ID 及北斗星酒店编号、账号和密码")
    start, end = report_window(snapshot.date())
    with requests.Session() as session:
        name = authenticate(session, hotel_code, username, password)
        if not name or (configured_name and name != configured_name):
            raise ValueError("北斗星 JL11 登录返回的酒店名称缺失或与配置不符")
        if business_day(session, hotel_code, name, report="JL11") <= end:
            return None
        payload = request_json(
            session, "GET", REPORT_PATH, referer=REPORT_PAGE, report="JL11",
            params={"beginDate": start.isoformat(), "endDate": end.isoformat(), "floorBuilding": ""},
        )
    if clock().date() != snapshot.date():
        raise ValueError("北斗星 JL11 采集跨过日期边界，本轮不写入")
    rows = transform(payload, hotel_id, name, snapshot)
    if not rows:
        raise ValueError("北斗星 JL11 无房型汇总，本轮保留原快照")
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
            print("SKIP [jl11] 北斗星昨日夜审尚未完成，下轮重试。")
            return 0
        if not args.dry_run:
            sync_mysql(rows)
        start, end = rows[0]["period_start"], rows[0]["period_end"]
        print(f"北斗星 JL11 {start} 至 {end} {'验证' if args.dry_run else '入库'}完成：{len(rows)} 个房型，"
              f"{sum(r['room_count'] for r in rows)} 房日，{sum(r['room_nights'] for r in rows)} 间夜，"
              f"房费 {sum(r['room_revenue'] for r in rows):.2f} 元")
        return 0
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"北斗星 JL11 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
