"""北斗星 RS01，首次回补最近 30 个完整营业日，之后只采昨日。"""
from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.account_entries import fetch_account_entries
from bdx_pms.collector import now_shanghai
from bdx_pms.daily_storage import collection_dates
from bdx_pms.rent_detail import fetch_rent_detail
from bdx_pms.room_analysis import business_day
from bdx_pms.room_revenue_storage import ROW_KEY, has_history, sync_mysql
from bdx_pms.settled_rent import check_room_revenue
from bdx_pms.storage import SOURCE
from OTA采集服务.bdx_login import authenticate


NIGHT_SUBJECTS = ("夜租", "全日租", "半日租", "钟点房", "小时租", "其它房租")


def match_entry(entries, amount):
    by_account = defaultdict(list)
    for account, fee, operator in entries:
        by_account[account].append((fee, operator))
    matches = [(account, lines) for account, lines in by_account.items() if sum(fee for fee, _ in lines) == amount]
    if len(matches) != 1:
        return None, None
    account, lines = matches[0]
    operators = {operator for _, operator in lines if operator}
    return account, next(iter(operators)) if len(operators) == 1 else None


def make_rows(stays, entries, hotel_id, hotel_name, day, snapshot):
    grouped = {}
    for stay in stays:
        charges = {subject: fee for subject, fee in stay["charges"].items() if fee}
        if not charges:
            charges = {next(iter(stay["charges"]), "房租"): Decimal(0)}
        primary = next((name for name in NIGHT_SUBJECTS if name in charges), next(iter(charges)))
        room, guest = stay["room_no"], stay["guest_name"]
        checkin_no = stay.get("checkin_no") or ""
        stay_type = "钟点房" if charges.keys() & {"钟点房", "小时租"} else "过夜" if "夜租" in charges else None
        for subject, fee in charges.items():
            account, operator = match_entry(entries.get((room, guest, subject), ()), fee)
            primary_charge = subject == primary
            row = {
                "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE, "business_date": day,
                "room_no": room, "room_type_name": stay["room_type_name"], "guest_name": guest,
                "customer_source": stay["customer_source"], "checkin_time": stay["checkin_time"],
                "checkout_time": stay.get("checkout_time"),
                "room_daily_price": stay["room_daily_price"] if primary_charge else None, "stay_type": stay_type,
                "charge_subject": subject, "room_nights": stay["room_nights"] if primary_charge else Decimal(0),
                "room_fee": fee, "operator_name": operator, "order_id": checkin_no, "source_payment_id": "",
                "snapshot_time": snapshot,
            }
            key = tuple(row[field] for field in ROW_KEY)
            identity = (checkin_no or account, guest, stay["checkin_time"], stay["room_type_name"])
            if key in grouped:
                previous, previous_identity = grouped[key]
                if not identity[0] or identity != previous_identity:
                    raise ValueError(f"北斗星 RS01 {day} 同房同科目存在无法区分的住宿明细，保留原数据")
                previous["room_fee"] += row["room_fee"]
                previous["room_nights"] += row["room_nights"]
                if previous["checkout_time"] != row["checkout_time"]:
                    previous["checkout_time"] = None
                if previous["operator_name"] != operator:
                    previous["operator_name"] = None
            else:
                grouped[key] = (row, identity)
    return [row for row, _ in grouped.values()]


def collect(hotel_id, hotel_code, username, password, configured_name, *, initialized, snapshot, clock=now_shanghai):
    if not (hotel_id and hotel_code and username and password):
        raise ValueError("请配置酒店 ID 及北斗星酒店编号、账号和密码")
    dates = collection_dates(snapshot.date(), initialized)
    if snapshot.hour < 5:
        return None
    rows = []
    with requests.Session() as session:
        hotel_name = authenticate(session, hotel_code, username, password)
        if not hotel_name or (configured_name and hotel_name != configured_name):
            raise ValueError("北斗星 RS01 登录返回的酒店名称缺失或与配置不符")
        if business_day(session, hotel_code, hotel_name, report="RS01") <= dates[-1]:
            return None
        for day in dates:
            stays = fetch_rent_detail(session, day, hotel_name)
            total = sum((fee for stay in stays for fee in stay["charges"].values()), Decimal(0))
            check_room_revenue(session, day, total, report="RS01", source="房租日报")
            entries = fetch_account_entries(session, day, hotel_name) if stays else {}
            day_rows = make_rows(stays, entries, hotel_id, hotel_name, day, snapshot)
            rows.extend(day_rows)
            nights = sum((row["room_nights"] for row in day_rows), Decimal(0))
            print(f"北斗星 RS01 {day} 核对通过，{len(day_rows)} 条、{nights} 间夜、房费 {total:.2f} 元")
    if clock().date() != snapshot.date():
        raise ValueError("北斗星 RS01 采集跨过日期边界，本轮不写入")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只查询验证首次 30 天范围，不写入数据库")
    args = parser.parse_args(argv)
    hotel_id = os.getenv("HOTEL_ID", "").strip()
    hotel_code = os.getenv("BDX_PMS_HOTEL_CODE", "").strip()
    snapshot = now_shanghai().replace(microsecond=0)
    try:
        initialized = not args.dry_run and os.getenv("BDX_RS01_INITIALIZED") == "1"
        if not args.dry_run and not initialized:
            from ota_mysql_writer import connect_mysql

            with connect_mysql() as connection:
                initialized = has_history(connection, hotel_id)
        rows = collect(
            hotel_id, hotel_code, os.getenv("BDX_PMS_USERNAME", "").strip(), os.getenv("BDX_PMS_PASSWORD", ""),
            os.getenv("BDX_PMS_HOTEL_NAME", "").strip(), initialized=initialized, snapshot=snapshot,
        )
        if rows is None:
            print("SKIP [rs01] 北斗星 RS01 从 05:00 起且昨日夜审完成后采集，下轮重试。")
            return 0
        if not args.dry_run:
            sync_mysql(rows, hotel_id, snapshot, initialized=initialized)
        dates = collection_dates(snapshot.date(), initialized)
        print(f"北斗星 RS01 {dates[0]} 至 {dates[-1]} {'验证' if args.dry_run else '入库'}完成，共 {len(rows)} 条。")
        return 0
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"北斗星 RS01 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
