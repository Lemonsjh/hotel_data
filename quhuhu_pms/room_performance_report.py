"""去呼呼 JL01 房型经营日报：综合营业日报-房型（昨日），与 JY01 全店总计对账。"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.room_performance_storage import sync_mysql
from quhuhu_pms.common import MAPPING_PLATFORM, SOURCE, batch, check, dec, night_audit_date, now_shanghai, quhuhu_session, run, to_int

Q2 = Decimal("0.01")
ZERO = Decimal("0.00")


def ratio(num: Decimal, denom: Decimal | int) -> Decimal:
    d = Decimal(denom)
    return ZERO if d <= 0 else (num / d).quantize(Q2, rounding=ROUND_HALF_UP)


def room_type_id_map(items) -> dict[str, str]:
    check(isinstance(items, list) and bool(items), "去呼呼房型字典为空")
    valid, fallback = {}, {}
    for x in items:
        name, code = str(x.get("roomTypeName") or "").strip(), str(x.get("roomTypeNo") or "").strip()
        if name and code:
            (valid if x.get("isValid") else fallback).setdefault(name, code)
    return {**fallback, **valid}


def parse_room_type_stats(payload, expected_totals: tuple[int, Decimal, Decimal], label: str) -> list[dict]:
    items = (payload or {}).get("roomTypeStatList") if isinstance(payload, dict) else None
    check(isinstance(items, list) and bool(items), f"去呼呼 {label} 未返回房型明细")
    totals = [x for x in items if isinstance(x, dict) and str(x.get("roomTypeName") or "").strip() in {"总计", "合计"}]
    detail = [x for x in items if x not in totals]
    check(len(totals) == 1 and bool(detail), f"去呼呼 {label} 缺少明细或唯一总计行")

    rows, seen = [], set()
    for x in detail:
        name = str(x.get("roomTypeName") or "").strip()
        check(bool(name) and name not in seen, f"去呼呼 {label} 房型名称缺失或重复：{name!r}")
        seen.add(name)
        all_r = to_int(x.get("roomsAll"), f"{label}.{name}.roomsAll")
        rn = dec(x.get("roomnights"), f"{label}.{name}.roomnights", quant="0.01")
        rev = dec(x.get("totalRoomrate"), f"{label}.{name}.totalRoomrate", quant="0.01")
        chk = to_int(x.get("roomsCheckedin"), f"{label}.{name}.roomsCheckedin")
        check(rn >= 0, f"去呼呼 {label} 房型 {name} 间夜无效")
        rows.append(dict(
            room_type_name=name, room_count=all_r, room_nights=rn, room_revenue=rev,
            overnight_room_count=chk,
            occupancy_rate=ratio(rn * 100, all_r),
            adr=ratio(rev, rn),
            revpar=ratio(rev, all_r),
            overnight_occupancy_rate=ratio(Decimal(chk) * 100, all_r),
        ))

    actual = (sum(r["room_count"] for r in rows), sum(r["room_nights"] for r in rows), sum(r["room_revenue"] for r in rows))
    t = totals[0]
    footer = (to_int(t.get("roomsAll"), f"{label}.总计.roomsAll"),
              dec(t.get("roomnights"), f"{label}.总计.roomnights", quant="0.01"),
              dec(t.get("totalRoomrate"), f"{label}.总计.totalRoomrate", quant="0.01"))
    check(actual == footer == expected_totals,
          f"去呼呼 {label} 房型合计 {actual} 与报表总计 {footer} 或 JY01 {expected_totals} 不一致，本轮不写入")
    return rows


def jy01_totals(api, start: str, end: str, label: str) -> tuple[int, Decimal, Decimal]:
    data = api("GET", "/api/report/queryComprehensiveByDate.do", params={"startDate": start, "endDate": end}, label=f"{label}对账")
    items = (data or {}).get("reportList") if isinstance(data, dict) else None
    totals = [x for x in (items or []) if isinstance(x, dict) and str(x.get("hotelDate") or "").strip() in {"合计", "总计"}]
    check(len(totals) == 1, f"去呼呼 {label} 缺少同区间 JY01 合计行")
    t = totals[0]
    return (to_int(t.get("roomsAll"), "JY01.roomsAll"),
            dec(t.get("roomnights"), "JY01.roomnights", quant="0.01"),
            dec(t.get("totalRoomrate"), "JY01.totalRoomrate", quant="0.01"))


def collect(hotel_id, username, password, configured_name, snapshot: datetime, clock=now_shanghai):
    day = snapshot.date() - timedelta(days=1)
    d = day.isoformat()
    with quhuhu_session(username, password, configured_name) as (hotel_name, api):
        if night_audit_date(api) <= day:
            return None
        ids = room_type_id_map(api("GET", "/api/roomType/queryAll.do", params={}, label="房型字典"))
        expected = jy01_totals(api, d, d, f"JL01 {d}")
        payload = api("GET", "/api/report/queryComprehensiveDailyByRoomType.do", params={"startDate": d, "endDate": d}, label="房型营业日报")
    check(clock().date() == snapshot.date(), "去呼呼 JL01 采集跨过日期边界，本轮不写入")
    stats = parse_room_type_stats(payload, expected, f"JL01 {d}")
    base = {**batch(hotel_id, hotel_name, snapshot), "business_date": day, "room_type_id": None}
    rows = []
    for r in stats:
        rt_id = ids.get(r["room_type_name"])
        check(bool(rt_id), f"去呼呼 JL01 房型「{r['room_type_name']}」未匹配到房型编号")
        rows.append({**base, "room_type_name": r["room_type_name"], "pms_rate_room_type_id": rt_id,
                     "room_nights": r["room_nights"], "occupancy_rate": r["occupancy_rate"],
                     "room_revenue": r["room_revenue"], "adr": r["adr"], "revpar": r["revpar"]})
    return rows


def execute(hotel_id, username, password, configured_name, snapshot, dry):
    rows = collect(hotel_id, username, password, configured_name, snapshot)
    if rows is None:
        return None
    if not dry:
        sync_mysql(rows, source=SOURCE, mapping_platform=MAPPING_PLATFORM)
    return (f"{rows[0]['business_date']} {len(rows)} 个房型，"
            f"{sum(r['room_nights'] for r in rows)} 间夜，房费 {sum(r['room_revenue'] for r in rows):.2f} 元")


def main(argv=None) -> int:
    return run("jl01", argv, execute)


if __name__ == "__main__":
    raise SystemExit(main())
