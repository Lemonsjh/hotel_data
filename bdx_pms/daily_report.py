"""北斗星 JY01 经理日报的全店总营业指标。"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.collector import now_shanghai
from bdx_pms.daily_storage import DIMENSION, collection_dates, has_history, sync_mysql
from bdx_pms.manager_daily import fetch_manager_daily
from bdx_pms.room_analysis import business_day
from bdx_pms.settled_rent import check_room_revenue
from bdx_pms.storage import SOURCE
from OTA采集服务.bdx_login import authenticate


def collect(hotel_id, hotel_code, username, password, configured_name, *, initialized, snapshot, clock=now_shanghai):
    if not (hotel_id and hotel_code and username and password):
        raise ValueError("请配置酒店 ID 及北斗星酒店编号、账号和密码")
    dates = collection_dates(snapshot.date(), initialized)
    rows = []
    with requests.Session() as session:
        hotel_name = authenticate(session, hotel_code, username, password)
        if not hotel_name or (configured_name and hotel_name != configured_name):
            raise ValueError("北斗星 JY01 登录返回的酒店名称缺失或与配置不符")
        if business_day(session, hotel_code, hotel_name, report="JY01") <= dates[-1]:
            return None
        for day in dates:
            metrics = fetch_manager_daily(session, day, hotel_name)
            check_room_revenue(session, day, metrics["room_revenue"], report="JY01", source="经理日报")
            rows.append({
                "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE,
                "business_date": day, "dimension_type": DIMENSION, "dimension_name": DIMENSION,
                "room_type_id": None, "snapshot_time": snapshot, **metrics,
            })
    if clock().date() != snapshot.date():
        raise ValueError("北斗星 JY01 采集跨过日期边界，本轮不写入")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只查询验证首次 30 天范围，不写入数据库")
    args = parser.parse_args(argv)
    hotel_id = os.getenv("HOTEL_ID", "").strip()
    hotel_code = os.getenv("BDX_PMS_HOTEL_CODE", "").strip()
    snapshot = now_shanghai().replace(microsecond=0)
    try:
        initialized = False
        if not args.dry_run:
            from ota_mysql_writer import connect_mysql

            with connect_mysql() as connection:
                initialized = has_history(connection, hotel_id)
        rows = collect(
            hotel_id, hotel_code, os.getenv("BDX_PMS_USERNAME", "").strip(), os.getenv("BDX_PMS_PASSWORD", ""),
            os.getenv("BDX_PMS_HOTEL_NAME", "").strip(), initialized=initialized, snapshot=snapshot,
        )
        if rows is None:
            print("SKIP [jy01] 北斗星昨日夜审尚未完成，下轮重试。")
            return 0
        if not args.dry_run:
            sync_mysql(rows)
        latest = rows[-1]
        print(f"北斗星 JY01 {rows[0]['business_date']} 至 {latest['business_date']} "
              f"{'验证' if args.dry_run else '入库'}完成：{len(rows)} 天。"
              f"昨日总房 {latest['room_count']}、间夜 {latest['room_nights']}、房费 {latest['room_revenue']:.2f} 元")
        return 0
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"北斗星 JY01 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
