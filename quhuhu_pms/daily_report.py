"""去呼呼 JY01 经营日报：综合营业数据表（全店总营业指标）并与房型日报总计对账。"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.daily_storage import COLUMNS, DIMENSION, TABLE, collection_dates, has_history
from bdx_pms.report_storage import batch_identity, replace_metrics, transaction
from OTA采集服务.pms_history_retention import cleanup_history
from quhuhu_pms.common import SOURCE, batch, check, dec, night_audit_date, now_shanghai, quhuhu_session, run, to_int

CHECK_FIELDS = (
    ("roomsAll", "room_count", True),
    ("roomnights", "room_nights", False),
    ("totalRoomrate", "room_revenue", False),
    ("roomsCheckedin", "sold_rooms", True),
    ("emptyRooms", "remaining_rooms", True),
)


def parse_comprehensive_by_date(payload, dates: list[date], *, hotel_id: str, hotel_name: str, snapshot: datetime) -> list[dict]:
    items = (payload or {}).get("reportList") if isinstance(payload, dict) else None
    check(isinstance(items, list) and bool(items), "去呼呼 JY01 综合营业数据表为空，本轮不写入")
    totals = [x for x in items if isinstance(x, dict) and str(x.get("hotelDate") or "").strip() in {"合计", "总计"}]
    daily = [x for x in items if x not in totals]
    check(len(totals) <= 1 and len(daily) == len(dates),
          f"去呼呼 JY01 营业日数量不符：期望 {len(dates)} 天，实际 {len(daily)} 天")

    base = {**batch(hotel_id, hotel_name, snapshot), "dimension_type": DIMENSION, "dimension_name": DIMENSION,
            "room_type_id": None, "orders_today": None}
    rows = []
    for day, item in zip(dates, daily):
        raw = str(item.get("hotelDate") or "").strip()
        check(raw in {day.strftime("%m-%d"), day.isoformat()}, f"去呼呼 JY01 营业日顺序或范围不符：{day} vs {raw!r}")
        tag = day.isoformat()
        rows.append({
            **base, "business_date": day,
            "room_count": to_int(item.get("roomsAll"), f"{tag}.roomsAll"),
            "room_nights": dec(item.get("roomnights"), f"{tag}.roomnights", quant="0.01"),
            "room_revenue": dec(item.get("totalRoomrate"), f"{tag}.totalRoomrate", quant="0.01"),
            "occupancy_rate": dec(item.get("rentRate"), f"{tag}.rentRate", quant="0.01"),
            "adr": dec(item.get("averTotalRoomrate"), f"{tag}.averTotalRoomrate", quant="0.01"),
            "revpar": dec(item.get("roomRevenues"), f"{tag}.roomRevenues", quant="0.01"),
            "sold_rooms": to_int(item.get("roomsCheckedin"), f"{tag}.roomsCheckedin"),
            "remaining_rooms": to_int(item.get("emptyRooms"), f"{tag}.emptyRooms"),
        })
    if totals:
        for src_k, dst_k, is_int in CHECK_FIELDS:
            exp = to_int(totals[0].get(src_k), f"合计.{src_k}") if is_int else dec(totals[0].get(src_k), f"合计.{src_k}", quant="0.01")
            act = sum(r[dst_k] for r in rows)
            check(act == exp, f"去呼呼 JY01 逐日合计与表尾合计行 {src_k} 不一致（{act} != {exp}），本轮不写入")
    return rows


def check_against_room_type_total(latest_row: dict, room_type_payload) -> None:
    stats = (room_type_payload or {}).get("roomTypeStatList") if isinstance(room_type_payload, dict) else None
    totals = [x for x in (stats or []) if isinstance(x, dict) and str(x.get("roomTypeName") or "").strip() in {"总计", "合计"}]
    check(len(totals) == 1, "去呼呼房型日报缺少唯一总计行，无法完成 JY01 对账")
    for src_k, dst_k, is_int in CHECK_FIELDS:
        exp = to_int(totals[0].get(src_k), f"房型总计.{src_k}") if is_int else dec(totals[0].get(src_k), f"房型总计.{src_k}", quant="0.01")
        check(latest_row[dst_k] == exp,
              f"去呼呼 JY01 与房型日报在 {latest_row['business_date']} 的 {src_k} 不一致（{latest_row[dst_k]} != {exp}），本轮不写入")


def sync_mysql(rows: list[dict], connection=None) -> None:
    hotel_id, snapshot = batch_identity(rows, SOURCE, "JY01")
    days = {r.get("business_date") for r in rows}
    check(len(days) == len(rows) and days in [set(collection_dates(snapshot.date(), i)) for i in (True, False)],
          "去呼呼 JY01 日期重复或不完整")
    with transaction(connection) as cur:
        replace_metrics(cur, TABLE, COLUMNS, rows, SOURCE, "business_date BETWEEN %s AND %s",
                        (min(days), max(days)), "去呼呼 JY01")
        cleanup_history(cur, TABLE, hotel_id, SOURCE, snapshot)


def collect(hotel_id, username, password, configured_name, *, initialized: bool, snapshot: datetime, clock=now_shanghai):
    dates = collection_dates(snapshot.date(), initialized)
    first, last = dates[0].isoformat(), dates[-1].isoformat()
    with quhuhu_session(username, password, configured_name) as (hotel_name, api):
        if night_audit_date(api) <= dates[-1]:
            return None
        by_date = api("GET", "/api/report/queryComprehensiveByDate.do", params={"startDate": first, "endDate": last}, label="综合营业数据表")
        by_rt = api("GET", "/api/report/queryComprehensiveDailyByRoomType.do", params={"startDate": last, "endDate": last}, label="房型营业日报")
    check(clock().date() == snapshot.date(), "去呼呼 JY01 采集跨过日期边界，本轮不写入")
    rows = parse_comprehensive_by_date(by_date, dates, hotel_id=hotel_id, hotel_name=hotel_name, snapshot=snapshot)
    check_against_room_type_total(rows[-1], by_rt)
    return rows


def execute(hotel_id, username, password, configured_name, snapshot, dry, *, initialized: bool):
    rows = collect(hotel_id, username, password, configured_name, initialized=initialized, snapshot=snapshot)
    if rows is None:
        return None
    if not dry:
        sync_mysql(rows)
    latest = rows[-1]
    return (f"{rows[0]['business_date']} 至 {latest['business_date']}（{len(rows)} 天），"
            f"昨日总房 {latest['room_count']}、间夜 {latest['room_nights']}、房费 {latest['room_revenue']:.2f} 元、"
            f"出租率 {latest['occupancy_rate']}%、ADR {latest['adr']:.2f}、RevPAR {latest['revpar']:.2f}")


def main(argv=None) -> int:
    return run("jy01", argv, execute, history=has_history)


if __name__ == "__main__":
    raise SystemExit(main())
