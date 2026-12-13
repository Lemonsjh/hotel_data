"""北斗星 RS01 按入账营业日写入房费明细。"""
from __future__ import annotations

from datetime import datetime

import pymysql

from bdx_pms.daily_storage import collection_dates
from bdx_pms.storage import SOURCE
from OTA采集服务.pms_history_retention import cleanup_history

TABLE = "rs01_room_revenue_daily"
COLUMNS = (
    "hotel_id", "hotel_name", "source_platform", "business_date", "room_no", "room_type_name",
    "room_type_id", "guest_name", "customer_source", "checkin_time", "checkout_time", "rack_rate",
    "price_type", "room_daily_price", "stay_type", "charge_subject", "room_nights", "room_fee",
    "operator_name", "order_id", "source_payment_id", "channel_unit_id", "snapshot_time",
)
ROW_KEY = ("order_id", "business_date", "room_no", "charge_subject", "source_payment_id")


def has_history(connection, hotel_id: str, *, source=SOURCE) -> bool:
    try:
        with connection.cursor() as cur:
            cur.execute(f"SELECT 1 FROM `{TABLE}` WHERE hotel_id=%s AND source_platform=%s LIMIT 1", (hotel_id, source))
            return cur.fetchone() is not None
    except pymysql.MySQLError as exc:
        if exc.args and exc.args[0] == 1146:
            return False
        raise


def sync_mysql(rows: list[dict], hotel_id: str, snapshot: datetime, *, initialized: bool, connection=None,
               source=SOURCE, mapping_platform="pms_bdx") -> None:
    label = source.removeprefix("PMS（").removesuffix("）")
    if not hotel_id or not isinstance(snapshot, datetime):
        raise ValueError(f"{label} RS01 缺少酒店或采集时间")
    days = collection_dates(snapshot.date(), initialized)
    records = [{column: row.get(column) for column in COLUMNS} for row in rows]
    hotel_name = records[0]["hotel_name"] if records else None
    for record in records:
        if (
            record["hotel_id"] != hotel_id or record["source_platform"] != source or not hotel_name
            or record["hotel_name"] != hotel_name or record["snapshot_time"] != snapshot
            or record["business_date"] not in days or not record["room_no"]
            or not record["charge_subject"] or record["room_fee"] is None
        ):
            raise ValueError(f"{label} RS01 酒店、日期、科目或明细不符")
        record["order_id"] = record["order_id"] or ""
        record["source_payment_id"] = record["source_payment_id"] or ""
    if len({tuple(row[key] for key in ROW_KEY) for row in records}) != len(records):
        raise ValueError(f"{label} RS01 房费明细唯一键重复")

    scope = "hotel_id=%s AND business_date BETWEEN %s AND %s"
    params = (hotel_id, days[0], days[-1])
    owns = connection is None
    if owns:
        from ota_mysql_writer import connect_mysql
        connection = connect_mysql()
    try:
        with connection.cursor() as cur:
            cur.execute(f"SELECT source_platform, snapshot_time FROM `{TABLE}` WHERE {scope} FOR UPDATE", params)
            for existing in cur.fetchall():
                saved_source, stamp = ((existing["source_platform"], existing["snapshot_time"])
                                       if isinstance(existing, dict) else existing)
                if saved_source != source or stamp > snapshot:
                    raise ValueError(f"{label} RS01 目标营业日已有其他 PMS 或更新批次，保留原记录")
            cur.execute(f"DELETE FROM `{TABLE}` WHERE {scope} AND source_platform=%s", (*params, source))
            if records:
                cur.execute("SELECT source_room_type_name, room_type_id FROM hotel_room_type_mapping "
                            "WHERE hotel_id=%s AND source_platform=%s AND is_active=1 AND source_product_id=''",
                            (hotel_id, mapping_platform))
                aliases = {}
                for alias in cur.fetchall():
                    name, room_type_id = (
                        (alias["source_room_type_name"], alias["room_type_id"]) if isinstance(alias, dict) else alias
                    )
                    if name and room_type_id:
                        aliases.setdefault(name, set()).add(room_type_id)
                for record in records:
                    ids = aliases.get(record["room_type_name"], set())
                    record["room_type_id"] = next(iter(ids)) if len(ids) == 1 else None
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
