"""写入北斗星、选住 JL11 最新 30 日房型汇总快照。"""
from datetime import timedelta

from bdx_pms.storage import SOURCE
from bdx_pms.report_storage import transaction, batch_identity, insert_rows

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
    hotel_id, snapshot = batch_identity(rows, source, "JL11")
    start, end = report_window(snapshot.date())
    names = {row["room_type_name"] for row in rows}
    if "" in names or len(names) != len(rows) or any(
        row["snapshot_date"] != snapshot.date()
        or (row["period_start"], row["period_end"]) != (start, end)
        or (row["section"], row["dimension_code"], row["dimension_name"]) != ("summary", "", "")
        for row in rows
    ):
        raise ValueError(f"{label} JL11 酒店、批次、窗口或房型汇总不一致")

    with transaction(connection) as cur:
        cur.execute(f"SELECT source_platform, snapshot_date, snapshot_time, section, room_type_name, dimension_code "
                    f"FROM `{TABLE}` WHERE hotel_id=%s FOR UPDATE", (hotel_id,))
        for saved_source, day, stamp, section, name, dimension in cur.fetchall():
            if saved_source == source and stamp > snapshot:
                raise ValueError(f"{label} JL11 已有更新批次，本轮保留原快照")
            if saved_source != source and (day, section, dimension) == (snapshot.date(), "summary", "") and name in names:
                raise ValueError(f"{label} JL11 同批次房型已有其他 PMS 数据")
        cur.execute(f"DELETE FROM `{TABLE}` WHERE hotel_id=%s AND source_platform=%s", (hotel_id, source))
        insert_rows(cur, TABLE, COLUMNS, rows, mapping_platform)
