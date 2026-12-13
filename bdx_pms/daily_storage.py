"""北斗星 JY01 总营业指标写入与历史窗口。"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pymysql

from bdx_pms.storage import SOURCE

TABLE = "jy01_hotel_statistics_daily"
DIMENSION = "总营业指标"
RETENTION_DAYS = 400
COLUMNS = (
    "hotel_id", "hotel_name", "source_platform", "business_date", "dimension_type", "dimension_name",
    "room_type_id", "room_count", "room_nights", "room_revenue", "occupancy_rate", "adr", "revpar",
    "sold_rooms", "remaining_rooms", "orders_today", "snapshot_time",
)


def collection_dates(today: date, initialized: bool) -> list[date]:
    return [today - timedelta(days=offset) for offset in range(1 if initialized else 30, 0, -1)]


def has_history(connection, hotel_id: str, *, source=SOURCE) -> bool:
    try:
        with connection.cursor() as cur:
            cur.execute(
                f"SELECT 1 FROM `{TABLE}` WHERE hotel_id=%s AND source_platform=%s "
                "AND dimension_type=%s AND dimension_name=%s LIMIT 1",
                (hotel_id, source, DIMENSION, DIMENSION),
            )
            return cur.fetchone() is not None
    except pymysql.MySQLError as exc:
        if exc.args and exc.args[0] == 1146:
            return False
        raise


def sync_mysql(rows: list[dict], connection=None, *, source=SOURCE) -> None:
    label = source.removeprefix("PMS（").removesuffix("）")
    if not rows:
        raise ValueError(f"{label} JY01 无经营日报，保留已有数据")
    first = rows[0]
    hotel_id, hotel_name, snapshot = first.get("hotel_id"), first.get("hotel_name"), first.get("snapshot_time")
    if not hotel_id or not hotel_name or not isinstance(snapshot, datetime):
        raise ValueError(f"{label} JY01 缺少酒店或采集时间")
    days = {row.get("business_date") for row in rows}
    expected_windows = [set(collection_dates(snapshot.date(), initialized)) for initialized in (True, False)]
    if len(days) != len(rows) or days not in expected_windows or any(
        row.get("hotel_id") != hotel_id or row.get("hotel_name") != hotel_name
        or row.get("snapshot_time") != snapshot or row.get("source_platform", source) != source
        or row.get("dimension_type", DIMENSION) != DIMENSION or row.get("dimension_name", DIMENSION) != DIMENSION
        or row.get("room_type_id") is not None for row in rows
    ):
        raise ValueError(f"{label} JY01 酒店、日期、维度或批次不一致")

    scope = "source_platform=%s AND dimension_type=%s AND dimension_name=%s"
    identity = (source, DIMENSION, DIMENSION)
    dates = (min(days), max(days))
    records = []
    for row in rows:
        record = {column: row.get(column) for column in COLUMNS}
        record.update(source_platform=source, dimension_type=DIMENSION, dimension_name=DIMENSION)
        records.append(record)

    owns = connection is None
    if owns:
        from ota_mysql_writer import connect_mysql
        connection = connect_mysql()
    try:
        with connection.cursor() as cur:
            # 日报的唯一键用酒店名称的前 100 字。检查同名冲突时使用同一前缀。
            cur.execute(
                f"SELECT hotel_id, snapshot_time FROM `{TABLE}` WHERE {scope} AND business_date BETWEEN %s AND %s "
                "AND (hotel_id=%s OR LEFT(hotel_name, 100)=LEFT(%s, 100)) FOR UPDATE",
                (*identity, *dates, hotel_id, hotel_name),
            )
            for saved in cur.fetchall():
                saved_id, stamp = (saved["hotel_id"], saved["snapshot_time"]) if isinstance(saved, dict) else saved
                if saved_id != hotel_id:
                    raise ValueError(f"{label} JY01 同名日报属于其他酒店，保留原记录")
                if stamp > snapshot:
                    raise ValueError(f"{label} JY01 已有更新批次，保留原记录")
            cur.execute(f"DELETE FROM `{TABLE}` WHERE {scope} AND hotel_id=%s AND business_date BETWEEN %s AND %s",
                        (*identity, hotel_id, *dates))
            cur.executemany(f"INSERT INTO `{TABLE}` ({', '.join(COLUMNS)}) "
                            f"VALUES ({', '.join('%(' + column + ')s' for column in COLUMNS)})", records)
            cutoff = snapshot.date() - timedelta(days=RETENTION_DAYS - 1)
            cur.execute(f"DELETE FROM `{TABLE}` WHERE {scope} AND hotel_id=%s AND business_date < %s",
                        (*identity, hotel_id, cutoff))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        if owns:
            connection.close()
