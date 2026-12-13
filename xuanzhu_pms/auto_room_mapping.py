"""把选住直连快照补入统一房型映射。"""

from collections import defaultdict

from pymysql.cursors import DictCursor

from OTA采集服务.bypms_auto_mapping import apply_plan, build_plan, load_mapping_inputs
from OTA采集服务.room_type_enrichment import backfill_pms_aliases
from xuanzhu_pms.xuanzhu_room_status import MAPPING_PLATFORM, SOURCE


CHANNEL_NAMES = {"meituan": "Meituan", "ctrip": "Ctrip"}
ROOM_TABLES = ("pms_room_type_forecast", "pms_room_type_hourly_status",
               "jl01_room_type_performance_daily", "jl11_room_type_classification", "rs01_room_revenue_daily",
               "jd01_booking_detail", "jd02_guest_stay_detail")
PLAN_OPTIONS = {"pms_platform": MAPPING_PLATFORM, "marker_prefix": "XUANZHU"}


def verified_inputs(snapshots, today):
    rows = []
    names_by_id = defaultdict(set)
    for channel, (stamp, bindings) in snapshots.items():
        if channel not in CHANNEL_NAMES or stamp.date() != today:
            continue
        for row in bindings:
            native_id = row.get("pms_room_type_id")
            if not native_id:
                continue
            name = row["pms_room_type_name"]
            names_by_id[native_id].add(name)
            rows.append({"channel": CHANNEL_NAMES[channel], "relation_id": native_id,
                         "bypms_room_type_name": name, "relation_count": 1,
                         "channel_unit_id": row["ota_room_type_id"], "channel_unit_name": row["ota_room_type_name"]})
    master = {native_id: next(iter(names)) for native_id, names in names_by_id.items() if len(names) == 1}
    return rows, master


def synchronize(connection, hotel_id, hotel_name, ota_hotels, snapshots, today):
    rows, master = verified_inputs(snapshots, today)
    if not rows:
        return {}
    try:
        with connection.cursor(DictCursor) as cur:
            existing, goods = load_mapping_inputs(cur, hotel_id, optional_goods=True, lock=True)
            plan = build_plan(rows, existing, goods, master, reject_shared_names=True, **PLAN_OPTIONS)
            apply_plan(cur, hotel_id, hotel_name, ota_hotels, plan, **PLAN_OPTIONS)
            backfilled = backfill_pms_aliases(cur, hotel_id, SOURCE, ROOM_TABLES) if plan["aliases"] else 0
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return {**{kind: len(entries) for kind, entries in plan.items()}, "backfilled": backfilled}
