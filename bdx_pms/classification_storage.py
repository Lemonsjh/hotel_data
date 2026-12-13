"""写入北斗星 JL11 最新 30 日房型汇总快照。"""
from datetime import timedelta

from bdx_pms.storage import SOURCE

TABLE = "jl11_room_type_classification"
COLUMNS = (
    "hotel_id", "hotel_name", "source_platform", "snapshot_date", "period_start", "period_end",
    "section", "room_type_id", "room_type_name", "dimension_code", "dimension_name",
    "room_count", "room_nights", "occupancy_rate", "room_revenue", "average_room_price",
    "revpar", "overnight_room_count", "overnight_occupancy_rate", "snapshot_time",
)


def report_window(today):
    return today - timedelta(days=30), today - timedelta(days=1)


def sync_mysql(rows, connection=None, *, source=SOURCE, mapping_platform="pms_bdx"):
    label = source.removeprefix("PMS（").removesuffix("）")
    if not rows:
        raise ValueError(f"{label} JL11 无房型汇总，本轮保留原快照")
    first = rows[0]
    hotel_id, snapshot = first["hotel_id"], first["snapshot_time"]
    start, end = report_window(snapshot.date())
    names = {row["room_type_name"] for row in rows}
    if (not hotel_id or not first["hotel_name"] or "" in names or len(names) != len(rows) or any(
        row["hotel_id"] != hotel_id or row["hotel_name"] != first["hotel_name"] or row["source_platform"] != source
        or row["snapshot_time"] != snapshot or row["snapshot_date"] != snapshot.date()
        or (row["period_start"], row["period_end"]) != (start, end)
        or (row["section"], row["dimension_code"], row["dimension_name"]) != ("summary", "", "")
        for row in rows
    )):
        raise ValueError(f"{label} JL11 酒店、批次、窗口或房型汇总不一致")

    owns = connection is None
    if owns:
        from ota_mysql_writer import connect_mysql
        connection = connect_mysql()
    try:
        with connection.cursor() as cur:
            cur.execute(f"SELECT source_platform, snapshot_date, snapshot_time, section, room_type_name, dimension_code "
                        f"FROM `{TABLE}` WHERE hotel_id=%s FOR UPDATE", (hotel_id,))
            for saved_source, day, stamp, section, name, dimension in cur.fetchall():
                if saved_source == source and stamp > snapshot:
                    raise ValueError(f"{label} JL11 已有更新批次，本轮保留原快照")
                if saved_source != source and (day, section, dimension) == (snapshot.date(), "summary", "") and name in names:
                    raise ValueError(f"{label} JL11 同批次房型已有其他 PMS 数据")
            cur.execute("SELECT source_room_type_name, room_type_id FROM hotel_room_type_mapping "
                        "WHERE hotel_id=%s AND source_platform=%s AND is_active=1 AND source_product_id=''",
                        (hotel_id, mapping_platform))
            aliases = {}
            for name, room_id in cur.fetchall():
                if name and room_id:
                    aliases.setdefault(name, set()).add(room_id)
            records = []
            for row in rows:
                ids = aliases.get(row["room_type_name"], set())
                records.append({**row, "room_type_id": next(iter(ids)) if len(ids) == 1 else None})
            cur.execute(f"DELETE FROM `{TABLE}` WHERE hotel_id=%s AND source_platform=%s", (hotel_id, source))
            cur.executemany(f"INSERT INTO `{TABLE}` ({', '.join(COLUMNS)}) "
                            f"VALUES ({', '.join('%(' + column + ')s' for column in COLUMNS)})", records)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        if owns:
            connection.close()
