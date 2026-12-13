"""北斗星、选住 JY03 总营业指标的月度事务写入。"""
from datetime import timedelta
import re
from functools import partial

from bdx_pms.storage import SOURCE
from bdx_pms.report_storage import transaction, batch_identity, replace_metrics, DIMENSION, has_history as history
from OTA采集服务.pms_history_retention import cleanup_history

TABLE = "jy03_hotel_statistics_month"
MONTH_FORMAT = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
METRICS = ("room_count", "room_nights", "room_revenue", "occupancy_rate", "adr", "revpar")
COLUMNS = (
    "hotel_id", "hotel_name", "source_platform", "period_month", "dimension_type", "dimension_name",
    "room_type_id", *METRICS, "maintain_rooms", "snapshot_time",
)

has_history = partial(history, TABLE, dimension=True)

def sync_mysql(rows: list[dict], connection=None, *, source=SOURCE) -> None:
    label = source.removeprefix("PMS（").removesuffix("）")
    hotel_id, snapshot = batch_identity(rows, source, "JY03")
    latest = (snapshot.date() - timedelta(days=1)).strftime("%Y-%m")
    months = [row.get("period_month") for row in rows]
    if any(not isinstance(month, str) or not MONTH_FORMAT.fullmatch(month) or month[:4] == "0000"
           or month > latest for month in months) or len(set(months)) != len(rows):
        raise ValueError(f"{label} JY03 月份无效或重复")
    if any(row.get(metric) is None for row in rows for metric in METRICS):
        raise ValueError(f"{label} JY03 缺少营业指标")
    period = f"period_month IN ({', '.join(['%s'] * len(months))})"
    with transaction(connection) as cur:
        replace_metrics(cur, TABLE, COLUMNS, rows, source, period, sorted(months), f"{label} JY03")
        cleanup_history(cur, TABLE, hotel_id, source, snapshot)
