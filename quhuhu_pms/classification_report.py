"""去呼呼 JL11 最近 30 个完整营业日房型汇总，与同区间 JY01 合计对账。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.classification_storage import report_window, sync_mysql
from quhuhu_pms.common import MAPPING_PLATFORM, SOURCE, batch, check, night_audit_date, now_shanghai, quhuhu_session, run
from quhuhu_pms.room_performance_report import jy01_totals, parse_room_type_stats


def collect(hotel_id, username, password, configured_name, snapshot: datetime, clock=now_shanghai):
    start, end = report_window(snapshot.date())
    s, e = start.isoformat(), end.isoformat()
    with quhuhu_session(username, password, configured_name) as (hotel_name, api):
        if night_audit_date(api) <= end:
            return None
        expected = jy01_totals(api, s, e, f"JL11 {s}~{e}")
        payload = api("GET", "/api/report/queryComprehensiveDailyByRoomType.do",
                      params={"startDate": s, "endDate": e}, label="近30日房型营业日报")
    check(clock().date() == snapshot.date(), "去呼呼 JL11 采集跨过日期边界，本轮不写入")
    stats = parse_room_type_stats(payload, expected, f"JL11 {s}~{e}")
    base = {
        **batch(hotel_id, hotel_name, snapshot),
        "snapshot_date": snapshot.date(), "period_start": start, "period_end": end,
        "section": "summary", "room_type_id": None, "dimension_code": "", "dimension_name": "",
    }
    return [{
        **base,
        "room_type_name": r["room_type_name"],
        "room_count": r["room_count"],
        "room_nights": r["room_nights"],
        "occupancy_rate": r["occupancy_rate"] if r["room_count"] else None,
        "room_revenue": r["room_revenue"],
        "average_room_price": r["adr"],
        "revpar": r["revpar"] if r["room_count"] else None,
        "overnight_room_count": r["overnight_room_count"],
        "overnight_occupancy_rate": r["overnight_occupancy_rate"] if r["room_count"] else None,
    } for r in stats]


def execute(hotel_id, username, password, configured_name, snapshot, dry):
    rows = collect(hotel_id, username, password, configured_name, snapshot)
    if rows is None:
        return None
    if not dry:
        sync_mysql(rows, source=SOURCE, mapping_platform=MAPPING_PLATFORM)
    return (f"{rows[0]['period_start']} 至 {rows[0]['period_end']} {len(rows)} 个房型，"
            f"{sum(r['room_count'] for r in rows)} 房日，{sum(r['room_nights'] for r in rows)} 间夜，"
            f"房费 {sum(r['room_revenue'] for r in rows):.2f} 元")


def main(argv=None) -> int:
    return run("jl11", argv, execute)


if __name__ == "__main__":
    raise SystemExit(main())
