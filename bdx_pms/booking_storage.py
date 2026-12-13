"""北斗星、选住 JD01 按预计入住日期刷新并保留历史。"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path

from bdx_pms.storage import SOURCE

TABLE = "jd01_booking_detail"
RETENTION_DAYS = 90
COLUMNS = (
    "hotel_name", "hotel_id", "source_platform", "order_id", "booking_time", "contact",
    "guest_source", "member_level", "arrival_time", "departure_time", "room_type_name",
    "room_type_id", "room_count", "price_type", "room_price", "prepayment",
    "guarantee_method", "booking_status", "hold_time", "remarks", "operator_name", "snapshot_time",
)


def booking_windows(today: date, initial: bool) -> list[tuple[date, date]]:
    last = today + timedelta(days=30)
    if initial:
        return [(today - timedelta(days=29), today), (today + timedelta(days=1), last)]
    return [(today, last)]


def initial_marker(hotel_id: str, hotel_code: str, *, provider="bdx") -> Path:
    destination = [os.getenv(key, "") for key in (
        "HOTEL_OTA_MYSQL_HOST", "HOTEL_OTA_MYSQL_PORT", "HOTEL_OTA_MYSQL_DATABASE",
    )]
    key = hashlib.sha256(json.dumps([*destination, hotel_id, hotel_code]).encode()).hexdigest()
    output = Path(os.getenv("HOTEL_OTA_OUTPUT_DIR") or Path(__file__).resolve().parents[1] / "OTA数据")
    return output / f"{provider}_pms" / f"jd01_initial_{key}.done"


def sync_mysql(rows: list[dict], hotel_id: str, windows: list[tuple[date, date]],
               snapshot: datetime, connection=None, *, source=SOURCE, mapping_platform="pms_bdx") -> None:
    """Replace the surveyed window after both source queries have succeeded."""
    today = snapshot.date()
    windows = list(windows)
    if not hotel_id or windows not in (booking_windows(today, True), booking_windows(today, False)):
        raise ValueError(f"{source} JD01 入库的酒店或入住日期窗口无效")
    start_day, last_day = windows[0][0], windows[-1][1]
    if any(
        row.get("hotel_id") != hotel_id or row.get("source_platform") != source
        or row.get("snapshot_time") != snapshot or not row.get("order_id")
        or not isinstance(row.get("arrival_time"), datetime)
        or not start_day <= row["arrival_time"].date() <= last_day
        for row in rows
    ):
        raise ValueError(f"{source} JD01 预订明细的酒店、来源或入住日期不符")

    scope = "hotel_id=%s AND source_platform=%s AND arrival_time >= %s AND arrival_time < %s"
    args = (hotel_id, source, datetime.combine(start_day, time.min),
            datetime.combine(last_day + timedelta(days=1), time.min))
    owns = connection is None
    if owns:
        from ota_mysql_writer import connect_mysql
        connection = connect_mysql()
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT snapshot_time FROM `{TABLE}` WHERE {scope} "
                           "AND snapshot_time > %s LIMIT 1 FOR UPDATE", (*args, snapshot))
            if cursor.fetchone():
                raise ValueError(f"{source} JD01 已有更新的批次，本轮保留原数据")
            records = []
            if rows:
                cursor.execute(
                    "SELECT source_room_type_name, room_type_id FROM hotel_room_type_mapping "
                    "WHERE hotel_id=%s AND source_platform=%s AND is_active=1 AND source_product_id=''",
                    (hotel_id, mapping_platform),
                )
                aliases = {}
                for alias in cursor.fetchall():
                    name, room_id = ((alias["source_room_type_name"], alias["room_type_id"])
                                     if isinstance(alias, dict) else alias)
                    if name and room_id:
                        aliases.setdefault(name, set()).add(room_id)
                for row in rows:
                    matches = aliases.get(row.get("room_type_name"), set())
                    record = {column: row.get(column) for column in COLUMNS}
                    record["room_type_id"] = next(iter(matches)) if len(matches) == 1 else None
                    records.append(record)
            cursor.execute(f"DELETE FROM `{TABLE}` WHERE {scope}", args)
            if records:
                cursor.executemany(
                    f"INSERT INTO `{TABLE}` ({', '.join(COLUMNS)}) "
                    f"VALUES ({', '.join('%(' + column + ')s' for column in COLUMNS)})",
                    records,
                )
            cutoff = datetime.combine(today - timedelta(days=RETENTION_DAYS - 1), time.min)
            cursor.execute(f"DELETE FROM `{TABLE}` WHERE hotel_id=%s AND source_platform=%s AND arrival_time < %s",
                           (hotel_id, source, cutoff))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        if owns:
            connection.close()
