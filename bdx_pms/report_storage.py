"""选住和北斗星共用的报表事务、批次检查和统一房型匹配。"""
from contextlib import contextmanager
from datetime import datetime
import pymysql
from bdx_pms.storage import SOURCE

DIMENSION = "总营业指标"
SCOPE = "source_platform=%s AND dimension_type=%s AND dimension_name=%s"

@contextmanager
def transaction(connection):
    owns = connection is None
    if owns:
        from ota_mysql_writer import connect_mysql
        connection = connect_mysql()
    try:
        with connection.cursor() as cur:
            yield cur
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        if owns:
            connection.close()

def has_history(table, connection, hotel_id, *, source=SOURCE, dimension=False):
    scope = SCOPE if dimension else "source_platform=%s"
    args = (hotel_id, source, DIMENSION, DIMENSION) if dimension else (hotel_id, source)
    try:
        with connection.cursor() as cur:
            cur.execute(f"SELECT 1 FROM `{table}` WHERE hotel_id=%s AND {scope} LIMIT 1", args)
            return cur.fetchone() is not None
    except pymysql.MySQLError as exc:
        if exc.args and exc.args[0] == 1146:
            return False
        raise

def room_ids(cur, hotel_id, platform):
    cur.execute("SELECT source_room_type_name, room_type_id FROM hotel_room_type_mapping "
                "WHERE hotel_id=%s AND source_platform=%s AND is_active=1 AND source_product_id=''",
                (hotel_id, platform))
    aliases = {}
    for row in cur.fetchall():
        name, key = (row["source_room_type_name"], row["room_type_id"]) if isinstance(row, dict) else row
        if name and key:
            aliases.setdefault(name, set()).add(key)
    return {name: next(iter(keys)) for name, keys in aliases.items() if len(keys) == 1}

def insert_rows(cur, table, columns, rows, platform=None):
    if not rows:
        return
    records = [{column: row.get(column) for column in columns} for row in rows]
    if platform is not None:
        aliases = room_ids(cur, rows[0]["hotel_id"], platform)
        for record in records:
            record["room_type_id"] = aliases.get(record.get("room_type_name"))
    cur.executemany(f"INSERT INTO `{table}` ({', '.join(columns)}) "
                    f"VALUES ({', '.join('%(' + key + ')s' for key in columns)})", records)

def batch_identity(rows, source, report):
    first = rows[0] if rows else {}
    hotel, name, stamp = first.get("hotel_id"), first.get("hotel_name"), first.get("snapshot_time")
    if not hotel or not name or not isinstance(stamp, datetime):
        raise ValueError(f"{source} {report} 无明细或缺少酒店、采集时间")
    if any((r.get("hotel_id"), r.get("hotel_name"), r.get("snapshot_time"), r.get("source_platform"))
           != (hotel, name, stamp, source) for r in rows):
        raise ValueError(f"{source} {report} 酒店、来源或批次不一致")
    return hotel, stamp

def replace_by_day(cur, table, columns, rows, source, platform, scope, args, snapshot):
    # JL01、RS01 唯一键不含来源，按营业日锁定并检查其他来源和更新批次。
    cur.execute(f"SELECT source_platform, snapshot_time FROM `{table}` WHERE {scope} FOR UPDATE", args)
    for row in cur.fetchall():
        saved, stamp = (row["source_platform"], row["snapshot_time"]) if isinstance(row, dict) else row
        if saved != source or stamp > snapshot:
            raise ValueError(f"{source} {table} 目标营业日已有其他 PMS 或已有更新批次，保留原记录")
    cur.execute(f"DELETE FROM `{table}` WHERE {scope} AND source_platform=%s", (*args, source))
    insert_rows(cur, table, columns, rows, platform)

def replace_metrics(cur, table, columns, rows, source, period, dates, label):
    """JY01、JY03 唯一键按酒店名称的前 100 字匹配，写入前锁定同名记录。"""
    if any(r.get("dimension_type") != DIMENSION or r.get("dimension_name") != DIMENSION
           or r.get("room_type_id") is not None for r in rows):
        raise ValueError(f"{label} 总营业指标维度不一致")
    first = rows[0]
    hotel = first["hotel_id"]
    args = (source, DIMENSION, DIMENSION, *dates, hotel)
    cur.execute(f"SELECT hotel_id, snapshot_time FROM `{table}` WHERE {SCOPE} AND {period} "
                "AND (hotel_id=%s OR LEFT(hotel_name, 100)=LEFT(%s, 100)) FOR UPDATE",
                (*args, first["hotel_name"]))
    for row in cur.fetchall():
        saved, stamp = (row["hotel_id"], row["snapshot_time"]) if isinstance(row, dict) else row
        if saved != hotel:
            raise ValueError(f"{label} 同名报表属于其他酒店，保留原记录")
        if stamp > first["snapshot_time"]:
            raise ValueError(f"{label} 已有更新批次，保留原记录")
    cur.execute(f"DELETE FROM `{table}` WHERE {SCOPE} AND {period} AND hotel_id=%s", args)
    insert_rows(cur, table, columns, rows)
