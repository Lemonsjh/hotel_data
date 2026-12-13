"""北斗星 JL01 房型经营日报写入。"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from bdx_pms.storage import SOURCE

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
    if not rows:
        raise ValueError(f"{label} JL01 缺少昨日数据，保留原记录")
    first = rows[0]
    hotel_id, snapshot = first.get("hotel_id"), first.get("snapshot_time")
    keys = {(row.get("business_date"), row.get("room_type_name")) for row in rows}
    days = {day for day, _ in keys}
    if not hotel_id or not first.get("hotel_name") or not isinstance(snapshot, datetime):
        raise ValueError(f"{label} JL01 缺少酒店或采集时间")
    dates = collection_dates(snapshot.date())
    if len(keys) != len(rows) or dates[0] not in days or not days <= set(dates) or any(
        not row.get("room_type_name") or not row.get("pms_rate_room_type_id") or row.get("source_platform") != source
        or any(row.get(k) != first[k] for k in ("hotel_id", "hotel_name", "snapshot_time"))
        for row in rows
    ):
        raise ValueError(f"{label} JL01 批次的酒店、来源、营业日或房型不符")

    # 唯一键不含来源，先锁定本轮将写入的营业日，再拒绝其它 PMS 或更新批次。
    day_params = tuple(sorted(days))
    scope = f"hotel_id=%s AND business_date IN ({', '.join(['%s'] * len(day_params))})"
    args = (hotel_id, *day_params)
    owns = connection is None
    if owns:
        from ota_mysql_writer import connect_mysql
        connection = connect_mysql()
    try:
        with connection.cursor() as cur:
            cur.execute(f"SELECT source_platform, snapshot_time FROM `{TABLE}` WHERE {scope} FOR UPDATE", args)
            for saved in cur.fetchall():
                saved_source, stamp = (saved["source_platform"], saved["snapshot_time"]) if isinstance(saved, dict) else saved
                if saved_source != source:
                    raise ValueError(f"{label} JL01 目标营业日已有其他 PMS 来源数据")
                if stamp > snapshot:
                    raise ValueError(f"{label} JL01 已有更新的批次，本轮保留原数据")
            cur.execute(
                "SELECT source_room_type_name, room_type_id FROM hotel_room_type_mapping "
                "WHERE hotel_id=%s AND source_platform=%s AND is_active=1 AND source_product_id=''",
                (hotel_id, mapping_platform),
            )
            aliases = {}
            for alias in cur.fetchall():
                name, room_type_id = (
                    (alias["source_room_type_name"], alias["room_type_id"]) if isinstance(alias, dict) else alias
                )
                if name and room_type_id:
                    aliases.setdefault(name, set()).add(room_type_id)
            records = []
            for row in rows:
                ids = aliases.get(row["room_type_name"], set())
                records.append({**row, "room_type_id": next(iter(ids)) if len(ids) == 1 else None})

            cur.execute(f"DELETE FROM `{TABLE}` WHERE {scope} AND source_platform=%s", (*args, source))
            cur.executemany(
                f"INSERT INTO `{TABLE}` ({', '.join(COLUMNS)}) "
                f"VALUES ({', '.join('%(' + column + ')s' for column in COLUMNS)})", records,
            )
            cutoff = snapshot.date() - timedelta(days=RETENTION_DAYS - 1)
            cur.execute(f"DELETE FROM `{TABLE}` WHERE hotel_id=%s AND source_platform=%s AND business_date < %s",
                        (hotel_id, source, cutoff))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        if owns:
            connection.close()
