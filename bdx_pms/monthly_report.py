"""北斗星 JY03 全店月报，采集昨日所属月份及去年同期。"""
from __future__ import annotations

import argparse
import os
import sys
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.business_month import fetch_business_month
from bdx_pms.collector import now_shanghai
from bdx_pms.manager_daily import fetch_manager_month
from bdx_pms.monthly_storage import DIMENSION, has_history, sync_mysql
from bdx_pms.room_analysis import business_day
from bdx_pms.storage import SOURCE
from OTA采集服务.bdx_login import authenticate


def month_end(day: date) -> date:
    return day.replace(day=monthrange(day.year, day.month)[1])


def collection_cutoffs(today: date, initialized: bool, *, anchor_on_yesterday=False) -> list[date]:
    yesterday = today - timedelta(days=1)
    anchor = yesterday if initialized or anchor_on_yesterday else today
    periods = []
    for offset in range(1 if initialized else 3):
        year, month_index = divmod(anchor.year * 12 + anchor.month - 1 - offset, 12)
        start = date(year, month_index + 1, 1)
        if start > yesterday:
            continue
        last = month_end(start)
        cutoff = min(last, yesterday)
        prior_last = month_end(start.replace(year=year - 1))
        prior_cutoff = prior_last if cutoff == last else prior_last.replace(day=min(cutoff.day, prior_last.day))
        periods.extend((cutoff, prior_cutoff))
    return sorted(periods)


def monthly_metrics(raw, cutoff):
    if raw is None:
        return None
    capacity, nights, revenue = (raw[key] for key in ("room_count", "room_nights", "room_revenue"))
    if capacity == nights == revenue == 0:
        return None
    if capacity <= 0 or capacity != int(capacity) or nights < 0:
        raise ValueError(f"北斗星 JY03 {cutoff} 总房日或间夜无效")

    def rounded(value):
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return {"room_count": int(capacity), "room_nights": rounded(nights), "room_revenue": rounded(revenue),
            "occupancy_rate": rounded(nights * 100 / capacity),
            "adr": rounded(revenue / nights) if nights else Decimal("0.00"),
            "revpar": rounded(revenue / capacity), "maintain_rooms": None}


def collect(hotel_id, hotel_code, username, password, configured_name, *, initialized, snapshot, clock=now_shanghai):
    if not (hotel_id and hotel_code and username and password):
        raise ValueError("请配置酒店 ID 及北斗星酒店编号、账号和密码")
    cutoffs = collection_cutoffs(snapshot.date(), initialized)
    rows = []
    with requests.Session() as session:
        hotel_name = authenticate(session, hotel_code, username, password)
        if not hotel_name or (configured_name and hotel_name != configured_name):
            raise ValueError("北斗星 JY03 登录返回的酒店名称缺失或与配置不符")
        if business_day(session, hotel_code, hotel_name, report="JY03") <= cutoffs[-1]:
            return None
        for cutoff in cutoffs:
            source = "40031" if cutoff == month_end(cutoff) else "40029"
            raw = (fetch_business_month(session, cutoff.year, cutoff.month, hotel_name) if source == "40031"
                   else fetch_manager_month(session, cutoff, hotel_name))
            metrics = monthly_metrics(raw, cutoff)
            if metrics is None:
                if cutoff == cutoffs[-1]:
                    raise ValueError(f"北斗星 JY03 {cutoff:%Y-%m} 未返回目标月份，保留旧数据")
                continue
            rows.append({
                "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE,
                "period_month": cutoff.strftime("%Y-%m"), "dimension_type": DIMENSION, "dimension_name": DIMENSION,
                "room_type_id": None, "snapshot_time": snapshot, **metrics,
            })
            print(f"北斗星 JY03 已采集 {cutoff:%Y-%m} 截至 {cutoff:%m-%d}（{source}）："
                  f"{metrics['room_count']} 房日、{metrics['room_nights']} 间夜、房费 {metrics['room_revenue']:.2f} 元")
    if clock().date() != snapshot.date():
        raise ValueError("北斗星 JY03 采集跨过日期边界，本轮不写入")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只查询验证首次月报范围，不写入数据库")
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
            print("SKIP [jy03] 北斗星昨日夜审尚未完成，下轮重试。")
            return 0
        if not args.dry_run:
            sync_mysql(rows)
        print(f"北斗星 JY03 {'验证' if args.dry_run else '入库'}完成：{len(rows)} 个自然月。")
        return 0
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"北斗星 JY03 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
