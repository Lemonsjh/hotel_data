"""北斗星、选住 JL01 房型经营日报写入。"""
from datetime import date, timedelta

from bdx_pms.storage import SOURCE
from bdx_pms.report_storage import transaction, batch_identity, replace_by_day

TABLE = "jl01_room_type_performance_daily"
RETENTION_DAYS = 400
COLUMNS = (
    "hotel_id", "hotel_name", "source_platform", "business_date", "room_type_name", "room_type_id",
    "pms_rate_room_type_id", "room_nights", "occupancy_rate", "room_revenue", "adr", "revpar", "snapshot_time",
)

def collection_dates(today: date) -> list[date]:
    yesterday = today - timedelta(days=1)
    try:
        last_year = yesterday.replace(year=yesterday.year - 1)
    except ValueError:
        last_year = yesterday.replace(year=yesterday.year - 1, day=28)
    return [yesterday, last_year]

def sync_mysql(rows: list[dict], connection=None, *, source=SOURCE, mapping_platform="pms_bdx") -> None:
    label = source.removeprefix("PMS（").removesuffix("）")
    hotel_id, snapshot = batch_identity(rows, source, "JL01")
    keys = {(row.get("business_date"), row.get("room_type_name")) for row in rows}
    days = {day for day, _ in keys}
    dates = collection_dates(snapshot.date())
    if len(keys) != len(rows) or dates[0] not in days or not days <= set(dates) or any(
        not row.get("room_type_name") or not row.get("pms_rate_room_type_id") for row in rows
    ):
        raise ValueError(f"{label} JL01 批次的酒店、来源、营业日或房型不符")

    day_params = tuple(sorted(days))
    scope = f"hotel_id=%s AND business_date IN ({', '.join(['%s'] * len(day_params))})"
    args = (hotel_id, *day_params)
    with transaction(connection) as cur:
        replace_by_day(cur, TABLE, COLUMNS, rows, source, mapping_platform, scope, args, snapshot)
        cutoff = snapshot.date() - timedelta(days=RETENTION_DAYS - 1)
        cur.execute(f"DELETE FROM `{TABLE}` WHERE hotel_id=%s AND source_platform=%s AND business_date < %s",
                    (hotel_id, source, cutoff))
