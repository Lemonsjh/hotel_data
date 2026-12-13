"""北斗星 JY03 总营业指标的月度事务写入。"""
from __future__ import annotations

from datetime import datetime, timedelta
import re

import pymysql

from bdx_pms.storage import SOURCE
from OTA采集服务.pms_history_retention import cleanup_history

TABLE = "jy03_hotel_statistics_month"
DIMENSION = "总营业指标"
SCOPE = "source_platform=%s AND dimension_type=%s AND dimension_name=%s"
MONTH_FORMAT = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
METRICS = ("room_count", "room_nights", "room_revenue", "occupancy_rate", "adr", "revpar")
COLUMNS = (
    "hotel_id", "hotel_name", "source_platform", "period_month", "dimension_type", "dimension_name",
    "room_type_id", *METRICS, "maintain_rooms", "snapshot_time",
)


def has_history(connection, hotel_id: str, *, source=SOURCE) -> bool:
    try:
        with connection.cursor() as cur:
            cur.execute(f"SELECT 1 FROM `{TABLE}` WHERE hotel_id=%s AND {SCOPE} LIMIT 1",
                        (hotel_id, source, DIMENSION, DIMENSION))
            return cur.fetchone() is not None
    except pymysql.MySQLError as exc:
        if exc.args and exc.args[0] == 1146:
            return False
        raise


def sync_mysql(rows: list[dict], connection=None, *, source=SOURCE) -> None:
    label = source.removeprefix("PMS（").removesuffix("）")
    if not rows:
        raise ValueError(f"{label} JY03 无月报数据，保留已有数据")
    first = rows[0]
    hotel_id, hotel_name, snapshot = first.get("hotel_id"), first.get("hotel_name"), first.get("snapshot_time")
    if not hotel_id or not hotel_name or not isinstance(snapshot, datetime):
        raise ValueError(f"{label} JY03 缺少酒店或采集时间")
    latest = (snapshot.date() - timedelta(days=1)).strftime("%Y-%m")
    months = [row.get("period_month") for row in rows]
    if any(not isinstance(month, str) or not MONTH_FORMAT.fullmatch(month) or month[:4] == "0000"
           or month > latest for month in months) or len(set(months)) != len(rows):
        raise ValueError(f"{label} JY03 月份无效或重复")
    if any(
        row.get("hotel_id") != hotel_id or row.get("hotel_name") != hotel_name
        or row.get("snapshot_time") != snapshot or row.get("source_platform") != source
        or row.get("dimension_type") != DIMENSION or row.get("dimension_name") != DIMENSION
        or row.get("room_type_id") is not None or any(row.get(metric) is None for metric in METRICS)
        for row in rows
    ):
        raise ValueError(f"{label} JY03 酒店、维度、指标或批次不一致")

    records = [{column: row.get(column) for column in COLUMNS} for row in rows]
    targets = f"{SCOPE} AND period_month IN ({', '.join(['%s'] * len(months))})"
    args = (source, DIMENSION, DIMENSION, *sorted(months), hotel_id)
    owns = connection is None
    if owns:
        from ota_mysql_writer import connect_mysql
        connection = connect_mysql()
    try:
        with connection.cursor() as cur:
            # 月报唯一键按酒店名称的前 100 字匹配。
            cur.execute(f"SELECT hotel_id, snapshot_time FROM `{TABLE}` WHERE {targets} "
                        "AND (hotel_id=%s OR LEFT(hotel_name, 100)=LEFT(%s, 100)) FOR UPDATE", (*args, hotel_name))
            for saved in cur.fetchall():
                saved_id, stamp = (saved["hotel_id"], saved["snapshot_time"]) if isinstance(saved, dict) else saved
                if saved_id != hotel_id:
                    raise ValueError(f"{label} JY03 同名月报属于其他酒店，保留已有数据")
                if stamp > snapshot:
                    raise ValueError(f"{label} JY03 已有更新批次，保留已有数据")
            cur.execute(f"DELETE FROM `{TABLE}` WHERE {targets} AND hotel_id=%s", args)
            cur.executemany(f"INSERT INTO `{TABLE}` ({', '.join(COLUMNS)}) "
                            f"VALUES ({', '.join('%(' + column + ')s' for column in COLUMNS)})", records)
            cleanup_history(cur, TABLE, hotel_id, source, snapshot)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        if owns:
            connection.close()
