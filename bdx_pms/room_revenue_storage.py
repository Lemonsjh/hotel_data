"""北斗星、选住 RS01 按入账营业日写入房费明细。"""
from datetime import datetime
from functools import partial

from bdx_pms.daily_storage import collection_dates
from bdx_pms.storage import SOURCE
from bdx_pms.report_storage import transaction, replace_by_day, has_history as history
from OTA采集服务.pms_history_retention import cleanup_history

TABLE = "rs01_room_revenue_daily"
COLUMNS = (
    "hotel_id", "hotel_name", "source_platform", "business_date", "room_no", "room_type_name",
    "room_type_id", "guest_name", "customer_source", "checkin_time", "checkout_time", "rack_rate",
    "price_type", "room_daily_price", "stay_type", "charge_subject", "room_nights", "room_fee",
    "operator_name", "order_id", "source_payment_id", "channel_unit_id", "snapshot_time",
)
ROW_KEY = ("order_id", "business_date", "room_no", "charge_subject", "source_payment_id")

has_history = partial(history, TABLE)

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
    with transaction(connection) as cur:
        replace_by_day(cur, TABLE, COLUMNS, records, source, mapping_platform, scope, params, snapshot)
        cleanup_history(cur, TABLE, hotel_id, source, snapshot)
