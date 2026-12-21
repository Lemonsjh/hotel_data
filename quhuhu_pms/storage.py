"""去呼呼房型预测和小时房态写入同一个事务。"""
from __future__ import annotations

from datetime import datetime

from bdx_pms.report_storage import insert_rows, room_ids as fetch_room_ids, transaction
from OTA采集服务.pms_history_retention import cleanup_history
from quhuhu_pms.common import MAPPING_PLATFORM, SOURCE

FORECAST = "pms_room_type_forecast"
HOURLY = "pms_room_type_hourly_status"
ROOM_COLUMNS = (
    "hotel_id", "hotel_name", "source_platform", "snapshot_time", "stay_date",
    "room_type_name", "room_type_id", "pms_room_type_id", "total_rooms",
    "available_rooms", "occupied_rooms", "overbooking_rooms",
)


def sync_mysql(rows, connection=None):
    if not rows:
        raise ValueError("去呼呼房态为空，保留已入库的数据")
    first = rows[0]
    hotel_id, snapshot, hour = first.get("hotel_id"), first.get("snapshot_time"), first.get("snapshot_hour")
    room_ids = {r.get("pms_room_type_id") for r in rows}
    keys = ("hotel_id", "hotel_name", "snapshot_time", "snapshot_hour", "stay_date")
    if (
        not hotel_id or not first.get("hotel_name") or first.get("stay_date") is None
        or not isinstance(snapshot, datetime) or snapshot.replace(minute=0, second=0, microsecond=0) != hour
        or len(room_ids) != len(rows) or not all(room_ids)
        or any(r.get("source_platform") != SOURCE or not r.get("room_type_name")
               or any(r.get(k) != first.get(k) for k in keys) for r in rows)
    ):
        raise ValueError("去呼呼房态批次的酒店、房型或采集时间不一致")

    with transaction(connection) as cur:
        cur.execute(f"SELECT pms_room_type_id, source_platform, snapshot_time FROM `{HOURLY}` "
                    "WHERE hotel_id=%s AND snapshot_hour=%s FOR UPDATE", (hotel_id, hour))
        for item in cur.fetchall():
            room_id, src, saved = ((item["pms_room_type_id"], item["source_platform"], item["snapshot_time"])
                                   if isinstance(item, dict) else item)
            if src != SOURCE and room_id in room_ids:
                raise ValueError("同房型的小时房态已有其他 PMS 数据，本轮保留原快照")
            if src == SOURCE and saved > snapshot:
                raise ValueError("已有更新的去呼呼小时房态，本轮保留原快照")

        cur.execute(f"SELECT snapshot_time FROM `{FORECAST}` WHERE hotel_id=%s AND snapshot_time>%s "
                    "LIMIT 1 FOR UPDATE", (hotel_id, snapshot))
        if cur.fetchone():
            raise ValueError("已有更新的预测快照，本轮保留原快照")

        aliases = fetch_room_ids(cur, hotel_id, MAPPING_PLATFORM)
        mapped = [{**row, "room_type_id": aliases.get(row["room_type_name"])} for row in rows]
        cur.execute(f"DELETE FROM `{FORECAST}` WHERE hotel_id=%s", (hotel_id,))
        cur.execute(f"DELETE FROM `{HOURLY}` WHERE hotel_id=%s AND source_platform=%s AND snapshot_hour=%s",
                    (hotel_id, SOURCE, hour))
        for table, extra in ((FORECAST, ("room_revenue", "adr", "revpar")), (HOURLY, ("snapshot_hour",))):
            insert_rows(cur, table, ROOM_COLUMNS + extra, mapped)
        cleanup_history(cur, HOURLY, hotel_id, SOURCE, snapshot)
