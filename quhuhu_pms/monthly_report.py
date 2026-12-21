"""去呼呼 JY03 经营月报：综合营业日报的本月累计（本年及去年同期均按目标截止日取 dataOfCurMonth）。"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.monthly_report import collection_cutoffs, month_end
from bdx_pms.monthly_storage import DIMENSION, has_history, sync_mysql
from quhuhu_pms.common import SOURCE, batch, check, dec, night_audit_date, now_shanghai, quhuhu_session, run, to_int

FIELDS = (
    ("rooms_all", "room_count", True),
    ("rooms_in_maintenance", "maintain_rooms", True),
    ("roomnights", "room_nights", False),
    ("total_roomrate", "room_revenue", False),
    ("occupancy_rate", "occupancy_rate", False),
    ("avg_roomprice", "adr", False),
    ("revpar", "revpar", False),
)


def collection_months(today: date, initialized: bool) -> list[date]:
    """首次采当年 1 月至昨日所属月及其中最近 3 月的去年同期（元旦只采上年 12 月及同期）；日常采昨日所属月及去年同期。"""
    cutoffs = collection_cutoffs(today, initialized, anchor_on_yesterday=True)
    half = len(cutoffs) // 2
    prior = dict(zip(cutoffs[half:], cutoffs[:half]))
    latest = cutoffs[-1]
    if initialized or latest.year != today.year:
        return sorted((prior[latest], latest))
    ytd = [month_end(today.replace(month=m, day=1)) for m in range(1, latest.month)] + [latest]
    return sorted([*(prior[d] for d in ytd if d in prior), *ytd])


def parse_month_metrics(payload, cutoff: date) -> dict | None:
    items = (payload or {}).get("itemList") if isinstance(payload, dict) else None
    check(isinstance(items, list) and bool(items), f"去呼呼 JY03 {cutoff} 综合营业日报为空，本轮不写入")
    by_code = {str(x.get("itemCode") or "").strip(): x for x in items if isinstance(x, dict)}
    values = {}
    for code, dst, is_int in FIELDS:
        check(code in by_code, f"去呼呼 JY03 {cutoff} 缺少指标 {code}")
        raw = by_code[code].get("dataOfCurMonth")
        values[dst] = to_int(raw, f"{cutoff}.{code}") if is_int else dec(raw, f"{cutoff}.{code}", quant="0.01")
    if values["room_count"] == values["room_nights"] == values["room_revenue"] == 0:
        return None
    check(values["room_count"] > 0 and values["room_nights"] >= 0, f"去呼呼 JY03 {cutoff} 总房日或间夜无效")
    return values


def collect(hotel_id, username, password, configured_name, *, initialized: bool, snapshot: datetime, clock=now_shanghai):
    cutoffs = collection_months(snapshot.date(), initialized)
    latest = cutoffs[-1]
    rows = []
    with quhuhu_session(username, password, configured_name) as (hotel_name, api):
        if night_audit_date(api) <= latest:
            return None
        base = {**batch(hotel_id, hotel_name, snapshot), "dimension_type": DIMENSION, "dimension_name": DIMENSION, "room_type_id": None}
        for cutoff in cutoffs:
            data = api("GET", "/api/report/queryComprehensiveDaily.do", params={"hotelDate": cutoff.isoformat()}, label=f"综合营业日报({cutoff})")
            metrics = parse_month_metrics(data, cutoff)
            if metrics is None:
                check(cutoff != latest, f"去呼呼 JY03 {cutoff:%Y-%m} 无有效数据，保留旧记录")
                continue
            rows.append({**base, "period_month": cutoff.strftime("%Y-%m"), **metrics})
    check(clock().date() == snapshot.date(), "去呼呼 JY03 采集跨过日期边界，本轮不写入")
    return rows


def execute(hotel_id, username, password, configured_name, snapshot, dry, *, initialized: bool):
    rows = collect(hotel_id, username, password, configured_name, initialized=initialized, snapshot=snapshot)
    if rows is None:
        return None
    if not dry:
        sync_mysql(rows, source=SOURCE)
    months = [r["period_month"] for r in rows]
    latest = rows[-1]
    return (f"{len(rows)} 个月 {months}，最新 {latest['period_month']} "
            f"房日 {latest['room_count']}、间夜 {latest['room_nights']}、房费 {latest['room_revenue']:.2f} 元")


def main(argv=None) -> int:
    return run("jy03", argv, execute, history=has_history)


if __name__ == "__main__":
    raise SystemExit(main())
