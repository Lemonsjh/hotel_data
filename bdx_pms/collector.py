"""北斗星当天房型预测和小时房态。"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.revenue import collect_room_revenue, rate
from bdx_pms.room_status import parse_room_remain
from bdx_pms.storage import SOURCE, sync_mysql
from OTA采集服务.bdx_login import BASE_URL, authenticate


def now_shanghai() -> datetime:
    return datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)


def fetch_room_remain(session: requests.Session, stay_date: date, *, include_holds: bool) -> list[dict]:
    day = stay_date.isoformat()
    body = {
        "begin": day, "end": day, "day": "0", "floorBuilding": "",
        "inclucdeRepair": include_holds, "inclucdeLock": include_holds,
        "ForwardReairAndLock": "2", "ExcludeRoomTypes": "", "width": 440,
    }
    try:
        response = session.post(
            BASE_URL + "/Book/GetRoomRemain", json=body, timeout=20, allow_redirects=False,
            headers={"Origin": BASE_URL, "Referer": BASE_URL + "/default/futureroomfordefault",
                     "X-Requested-With": "XMLHttpRequest"},
        )
        if response.status_code != 200:
            raise RuntimeError(f"北斗星远期房态请求返回 HTTP {response.status_code}")
        payload = response.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError("北斗星未返回有效的远期房态，请检查登录和网络状态") from None
    return parse_room_remain(payload, stay_date)


def collect(hotel_id, hotel_code, username, password, configured_name, *, clock=now_shanghai) -> list[dict]:
    if not (hotel_id and hotel_code and username and password):
        raise ValueError("请配置酒店 ID 及北斗星酒店编号、账号和密码")
    snapshot = clock()
    stay_date = snapshot.date()
    with requests.Session() as session:
        hotel_name = authenticate(session, hotel_code, username, password)
        if not hotel_name:
            raise ValueError("北斗星登录未返回酒店名称，本轮不写入")
        if configured_name and hotel_name != configured_name:
            raise ValueError("北斗星返回的酒店与已保存的酒店名称不同，请在配置页重新登录确认")
        sellable = fetch_room_remain(session, stay_date, include_holds=True)
        bookings = fetch_room_remain(session, stay_date, include_holds=False)
        revenue = collect_room_revenue(session, stay_date, bookings)

    by_type = {row["pms_room_type_id"]: row for row in bookings}
    if set(by_type) != {row["pms_room_type_id"] for row in sellable}:
        raise ValueError("北斗星两次查询的房型范围不一致，本轮不写入")
    if clock().date() != stay_date:
        raise ValueError("北斗星采集跨过日期边界，本轮不写入")
    hour = snapshot.replace(minute=0, second=0, microsecond=0)
    for row in sellable:
        code = row["pms_room_type_id"]
        booking = by_type[code]
        if (row["total_rooms"] != booking["total_rooms"] or row["room_type_name"] != booking["room_type_name"]
                or row["occupied_rooms"] < booking["occupied_rooms"]
                or row["available_rooms"] > booking["available_rooms"]):
            raise ValueError("北斗星两次查询的房型或房量不一致，本轮不写入")
        row.update(
            hotel_id=hotel_id, hotel_name=hotel_name, source_platform=SOURCE,
            snapshot_time=snapshot, snapshot_hour=hour, stay_date=stay_date,
            occupied_rooms=booking["occupied_rooms"], room_revenue=revenue[code],
            adr=rate(revenue[code], booking["occupied_rooms"]), revpar=rate(revenue[code], row["total_rooms"]),
        )
    return sellable


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="采集北斗星当天房型预测和小时房态")
    parser.add_argument("--dry-run", action="store_true", help="只查询数据，不写入数据库")
    args = parser.parse_args(argv)
    try:
        rows = collect(
            os.environ.get("HOTEL_ID", "").strip(), os.environ.get("BDX_PMS_HOTEL_CODE", "").strip(),
            os.environ.get("BDX_PMS_USERNAME", "").strip(), os.environ.get("BDX_PMS_PASSWORD", ""),
            os.environ.get("BDX_PMS_HOTEL_NAME", "").strip(),
        )
        if not args.dry_run:
            sync_mysql(rows)
        print(f"北斗星 {rows[0]['stay_date']} 房态{'验证' if args.dry_run else '入库'}完成，{len(rows)} 个房型")
        return 0
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"北斗星房态执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
