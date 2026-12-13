"""北斗星、选住 JY01 总营业指标写入与历史窗口。"""
from datetime import date, timedelta
from functools import partial

from bdx_pms.storage import SOURCE
from bdx_pms.report_storage import transaction, batch_identity, replace_metrics, DIMENSION, SCOPE, has_history as history

TABLE = "jy01_hotel_statistics_daily"
RETENTION_DAYS = 400
COLUMNS = (
    "hotel_id", "hotel_name", "source_platform", "business_date", "dimension_type", "dimension_name",
    "room_type_id", "room_count", "room_nights", "room_revenue", "occupancy_rate", "adr", "revpar",
    "sold_rooms", "remaining_rooms", "orders_today", "snapshot_time",
)

def collection_dates(today: date, initialized: bool) -> list[date]:
    return [today - timedelta(days=offset) for offset in range(1 if initialized else 30, 0, -1)]

has_history = partial(history, TABLE, dimension=True)

def sync_mysql(rows: list[dict], connection=None, *, source=SOURCE) -> None:
    label = source.removeprefix("PMS（").removesuffix("）")
    defaults = dict(source_platform=source, dimension_type=DIMENSION, dimension_name=DIMENSION)
    records = [{**defaults, **row} for row in rows]
    hotel_id, snapshot = batch_identity(records, source, "JY01")
    days = {row.get("business_date") for row in rows}
    expected_windows = [set(collection_dates(snapshot.date(), initialized)) for initialized in (True, False)]
    if len(days) != len(rows) or days not in expected_windows:
        raise ValueError(f"{label} JY01 日期重复或不完整")
    with transaction(connection) as cur:
        replace_metrics(cur, TABLE, COLUMNS, records, source, "business_date BETWEEN %s AND %s",
                        (min(days), max(days)), f"{label} JY01")
        cutoff = snapshot.date() - timedelta(days=RETENTION_DAYS - 1)
        cur.execute(f"DELETE FROM `{TABLE}` WHERE {SCOPE} AND hotel_id=%s AND business_date < %s",
                    (source, DIMENSION, DIMENSION, hotel_id, cutoff))
