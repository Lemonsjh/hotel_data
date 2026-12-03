"""北斗星房型预测和小时房态写入同一个事务。"""

from datetime import datetime

from OTA采集服务.pms_history_retention import cleanup_history

SOURCE = "PMS（北斗星）"
FORECAST = "pms_room_type_forecast"
HOURLY = "pms_room_type_hourly_status"
ROOM_COLUMNS = (
    "hotel_id", "hotel_name", "source_platform", "snapshot_time", "stay_date",
    "room_type_name", "room_type_id", "pms_room_type_id", "total_rooms",
    "available_rooms", "occupied_rooms", "overbooking_rooms",
)


def sync_mysql(rows, connection=None):
    if not rows:
        raise ValueError("北斗星房态为空，保留已入库的数据")
    first = rows[0]
    hotel_id = first.get("hotel_id")
    snapshot = first.get("snapshot_time")
    hour = first.get("snapshot_hour")
    room_ids = {row.get("pms_room_type_id") for row in rows}
    batch_keys = ("hotel_id", "hotel_name", "snapshot_time", "snapshot_hour", "stay_date")
    if (
        not hotel_id or not first.get("hotel_name") or first.get("stay_date") is None
        or not isinstance(snapshot, datetime) or snapshot.replace(minute=0, second=0, microsecond=0) != hour
        or len(room_ids) != len(rows) or not all(room_ids)
        or any(row.get("source_platform") != SOURCE or not row.get("room_type_name")
               or any(row.get(key) != first.get(key) for key in batch_keys) for row in rows)
    ):
        raise ValueError("北斗星房态批次的酒店、房型或采集时间不一致")

    owns_connection = connection is None
    if owns_connection:
        from ota_mysql_writer import connect_mysql
        connection = connect_mysql()
    try:
        with connection.cursor() as cur:
            cur.execute(f"SELECT pms_room_type_id, source_platform, snapshot_time FROM `{HOURLY}` "
                        "WHERE hotel_id=%s AND snapshot_hour=%s FOR UPDATE", (hotel_id, hour))
            for existing in cur.fetchall():
                room_id, source, saved_at = (
                    (existing["pms_room_type_id"], existing["source_platform"], existing["snapshot_time"])
                    if isinstance(existing, dict) else existing
                )
                if source != SOURCE and room_id in room_ids:
                    raise ValueError("同房型的小时房态已有其他 PMS 数据，本轮保留原快照")
                if source == SOURCE and saved_at > snapshot:
                    raise ValueError("已有更新的北斗星小时房态，本轮保留原快照")

            cur.execute(f"SELECT snapshot_time FROM `{FORECAST}` WHERE hotel_id=%s AND snapshot_time>%s "
                        "LIMIT 1 FOR UPDATE", (hotel_id, snapshot))
            if cur.fetchone():
                raise ValueError("已有更新的预测快照，本轮保留原快照")

            cur.execute("SELECT source_room_type_name, room_type_id FROM hotel_room_type_mapping "
                        "WHERE hotel_id=%s AND source_platform='pms_bdx' AND is_active=1 "
                        "AND source_product_id=''", (hotel_id,))
            aliases = {}
            for alias in cur.fetchall():
                name, room_type_id = (
                    (alias["source_room_type_name"], alias["room_type_id"]) if isinstance(alias, dict) else alias
                )
                aliases.setdefault(name, set()).add(room_type_id)
            records = []
            for row in rows:
                ids = aliases.get(row["room_type_name"], set())
                records.append({**row, "room_type_id": next(iter(ids)) if len(ids) == 1 else None})

            cur.execute(f"DELETE FROM `{FORECAST}` WHERE hotel_id=%s", (hotel_id,))
            cur.execute(f"DELETE FROM `{HOURLY}` WHERE hotel_id=%s AND source_platform=%s AND snapshot_hour=%s",
                        (hotel_id, SOURCE, hour))
            for table, extra in ((FORECAST, ("room_revenue", "adr", "revpar")), (HOURLY, ("snapshot_hour",))):
                columns = ROOM_COLUMNS + extra
                cur.executemany(
                    f"INSERT INTO `{table}` ({', '.join(columns)}) "
                    f"VALUES ({', '.join('%(' + column + ')s' for column in columns)})", records,
                )
            cleanup_history(cur, HOURLY, hotel_id, SOURCE, snapshot)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        if owns_connection:
            connection.close()
