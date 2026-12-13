#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""余乐通房型级实时经营快照。

pms_room_type_forecast 记录「此刻各房型经营情况」，每次采集整批替换；
pms_room_type_hourly_status 是同一批数据按小时留档，用于观察日内变化。

口径
  · 房量   近 30 天有房态记录或当前在住的房号，按最近一次入住归到房型
  · 已售   在住房与本营业日已排房预订按房号去重，可售等于房量减已售
  · 房费   T_PriceList 营业日累计（05:00 为界），仅 F_RoomPriceOrOther='房价'
  · 房晚   每笔房费计 1，钟点房计 0.5
  · adr    房费 / 房晚，房晚为 0 时留 NULL
  · revpar 房费 / 房号数

房费是营业日到采集时刻的累计实际值，白天随时间增长，不是全日预测值。
余乐通没有超预订概念，overbooking_rooms 恒为 NULL。

用法
  python yolo_room_status_data.py              # 采集并落库
  python yolo_room_status_data.py --dry-run    # 只取数不落库
"""
from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

# 便携运行时是嵌入式发行版，脚本自身目录不在 sys.path 里，需显式加入
sys.path.insert(0, str(Path(__file__).resolve().parent))

from yolo_common import (  # noqa: E402
    SOURCE_PLATFORM,
    RowIssues,
    YoloError,
    apply_room_type_aliases,
    cleanup_rows,
    mysql_connection,
    query,
    report_main,
    save_output,
)
from yolo_sql import (  # noqa: E402
    ROOM_ORPHAN_REVENUE_QUERY,
    ROOM_RESERVED_COUNT,
    ROOM_REVENUE_QUERY,
    ROOM_STATUS_QUERY,
    ROOM_TYPE_ID_QUERY,
)

FORECAST_TABLE = "pms_room_type_forecast"
HOURLY_TABLE = "pms_room_type_hourly_status"

FORECAST_COLUMNS = [
    "hotel_id", "hotel_name", "source_platform", "snapshot_time", "stay_date",
    "room_type_name", "room_type_id", "pms_room_type_id", "total_rooms",
    "available_rooms", "occupied_rooms", "overbooking_rooms",
    "room_revenue", "adr", "revpar",
]
HOURLY_COLUMNS = [
    "hotel_id", "hotel_name", "source_platform", "snapshot_time", "snapshot_hour",
    "stay_date", "room_type_name", "room_type_id", "pms_room_type_id",
    "total_rooms", "available_rooms", "occupied_rooms", "overbooking_rooms",
]

BUSINESS_DAY_START = time(5, 0)   # 余乐通营业日以 05:00 为界
ROOM_LOOKBACK_DAYS = 30           # 房态有效范围：逾期的房号视为已停用
SUMMARY_FILE = "yolo_room_status_summary.json"


# ---------------------------------------------------------------------------
# 时间与取值
# ---------------------------------------------------------------------------


def business_window(moment: datetime) -> tuple[date, datetime, datetime]:
    """营业日与取数窗口；05:00 前仍属前一营业日。"""
    day = (moment - timedelta(hours=BUSINESS_DAY_START.hour)).date()
    start = datetime.combine(day, BUSINESS_DAY_START)
    return day, start, start + timedelta(days=1)


def to_decimal(value: str | None) -> Decimal:
    """客户端会把 0.00 输出成 .00，需补前导零后再解析。"""
    text = (value or "").strip()
    if text.startswith("."):
        text = "0" + text
    elif text.startswith("-."):
        text = "-0" + text[1:]
    try:
        result = Decimal(text)
    except InvalidOperation:
        raise YoloError(f"无法解析数值：{value!r}") from None
    if not result.is_finite():
        raise YoloError(f"无法解析数值：{value!r}")
    return result


def to_int(value: str | None) -> int:
    number = to_decimal(value)
    if number < 0 or number != number.to_integral_value():
        raise YoloError(f"计数必须是非负整数：{value!r}")
    return int(number)


def rounded(value: Decimal) -> Decimal:
    """目标列为 decimal(18,4)。"""
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def stamp_text(moment: datetime) -> str:
    """余乐通时间字段是 char，按定长文本比较。"""
    return moment.strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# 取数
# ---------------------------------------------------------------------------


def fetch_room_type_ids(config) -> tuple[dict[str, str], dict[str, str]]:
    """房型名称 → 余乐通房型标识（T_RoomInApps.f_id），并补入历史房型别名。

    返回 (映射, 实际生效的别名)。别名只用于「已从 T_RoomInApps 删除、
    但房间仍在营」的房型，编号取历史值，保证同一房型不会在维度上裂开。
    """
    rows = query(ROOM_TYPE_ID_QUERY, config, timeout=120,
                 required=("pms_room_type_id", "room_type_name"))
    mapping = {
        row["room_type_name"].strip(): row["pms_room_type_id"].strip()
        for row in rows
        if row["room_type_name"].strip()
    }
    if not mapping:
        raise YoloError("T_RoomInApps 没有可用房型，无法确定 pms_room_type_id。")
    applied = apply_room_type_aliases(mapping, config.hotel_id)
    return mapping, applied


def fetch_rooms(config, since: date, window: tuple[datetime, datetime] | None = None) -> list[dict[str, str]]:
    reserved_count = "0"
    if window is not None:
        start, end = window
        reserved_count = ROOM_RESERVED_COUNT.format(day_start=stamp_text(start), day_end=stamp_text(end))
    sql = ROOM_STATUS_QUERY.format(since=since.isoformat(), reserved_count=reserved_count)
    rows = query(sql, config, timeout=240,
                 required=("room_no", "room_type_name", "inhouse_count", "reserved_count"))
    if not rows:
        raise YoloError("房态查询为空，已保留上次快照。")
    return rows


def fetch_revenue(config, start: datetime, end: datetime) -> tuple[dict[str, dict], dict, RowIssues]:
    """房型 → 营业日房费与折算房晚；同时返回无主流水统计与逐行异常台账。"""
    window = {"start": stamp_text(start), "end": stamp_text(end)}
    revenue: dict[str, dict] = {}
    issues = RowIssues("房费")
    for row in query(ROOM_REVENUE_QUERY.format(**window), config, timeout=180,
                     required=("room_type_name", "room_revenue", "room_nights", "charge_count")):
        issues.seen()
        name = (row["room_type_name"] or "").strip()
        try:
            if name in revenue:
                raise YoloError("房费汇总房型重复")
            revenue[name] = {
                "room_revenue": to_decimal(row["room_revenue"]),
                "room_nights": to_decimal(row["room_nights"]),
                "charge_count": to_int(row["charge_count"]),
            }
        except YoloError as exc:
            issues.skip("房费数值非法，该房型房费留空", f"{name or '(空房型)'} → {exc}")
            revenue[name] = {"room_revenue": None, "room_nights": None, "charge_count": None}

    orphans = query(ROOM_ORPHAN_REVENUE_QUERY.format(**window), config, timeout=120)
    orphan = orphans[0] if orphans else {}
    try:
        orphan_stats = {
            "orphan_count": to_int(orphan.get("orphan_count", "0")),
            "orphan_revenue": to_decimal(orphan.get("orphan_revenue", "0")),
        }
    except YoloError:
        issues.skip("无主流水统计无法解析", str(orphan))
        orphan_stats = {"orphan_count": None, "orphan_revenue": None}
    return revenue, orphan_stats, issues


# ---------------------------------------------------------------------------
# 组装
# ---------------------------------------------------------------------------


def build_rows(rooms: list[dict[str, str]], type_ids: dict[str, str],
               revenue: dict[str, dict], config,
               moment: datetime, stay_date: date) -> tuple[list[dict], dict[str, int], dict[str, int], RowIssues]:
    """房号聚合到房型并关联房费；有缺口时只生成诊断预览。"""
    buckets: dict[str, dict] = {}
    seen: set[str] = set()
    skipped: dict[str, int] = {}
    issues = RowIssues("房态")
    inhouse_rooms = reserved_rooms = 0

    for room in rooms:
        issues.seen()
        room_no = room["room_no"].strip()
        if not room_no:
            issues.skip("空房号", "该行 F_KeyId 为空")
            continue
        if room_no in seen:
            issues.skip("房号重复，保留首行", room_no)
            continue
        seen.add(room_no)

        name = room["room_type_name"].strip()
        if not name:
            issues.skip("查不到房型", f"房号 {room_no}")
            continue
        if not type_ids.get(name):
            skipped[name] = skipped.get(name, 0) + 1
            issues.skip("房型没有有效标识", f"房号 {room_no} → {name}")
            continue
        try:
            inhouse = to_int(room["inhouse_count"]) > 0
            reserved = to_int(room["reserved_count"]) > 0
        except YoloError as exc:
            issues.skip("在住或预订数非法", f"房号 {room_no} → {exc}")
            continue

        bucket = buckets.setdefault(name, {"total": 0, "occupied": 0})
        bucket["total"] += 1
        bucket["occupied"] += int(inhouse or reserved)
        inhouse_rooms += int(inhouse)
        reserved_rooms += int(reserved)

    unknown = sorted(set(revenue) - set(buckets) - set(skipped))
    for name in unknown:
        issues.skip("房费所属房型不在房态中，房费未计入",
                    f"{name} → {revenue[name].get('room_revenue')} 元")

    rows: list[dict] = []
    # 按房型标识排序，保证每次采集的行序稳定；zfill 让数值序与字典序一致
    for name in sorted(buckets, key=lambda item: type_ids[item].zfill(12)):
        total = buckets[name]["total"]
        occupied = buckets[name]["occupied"]
        money = revenue.get(name, {})
        room_revenue = money.get("room_revenue", Decimal("0"))
        nights = money.get("room_nights", Decimal("0"))
        rows.append({
            "hotel_id": config.hotel_id,
            "hotel_name": config.hotel_name,
            "source_platform": SOURCE_PLATFORM,
            "snapshot_time": moment,
            "snapshot_hour": moment.replace(minute=0, second=0, microsecond=0),
            "stay_date": stay_date,
            "room_type_name": name,
            # 留给 room_type_enrichment 按名称回填 OTA 侧统一房型 ID
            "room_type_id": None,
            "pms_room_type_id": type_ids[name],
            "total_rooms": Decimal(total),
            "occupied_rooms": Decimal(occupied),
            "available_rooms": Decimal(total - occupied),
            "overbooking_rooms": None,
            "room_revenue": room_revenue,
            "adr": rounded(room_revenue / nights) if room_revenue is not None and nights else None,
            "revpar": rounded(room_revenue / total) if room_revenue is not None else None,
        })
    return rows, skipped, {"inhouse_rooms": inhouse_rooms, "reserved_rooms": reserved_rooms}, issues


# ---------------------------------------------------------------------------
# 落库
# ---------------------------------------------------------------------------


def column_sql(columns: list[str]) -> str:
    return ", ".join(f"`{name}`" for name in columns)


def placeholders(columns: list[str]) -> str:
    return ", ".join(["%s"] * len(columns))


def sync_snapshot(rows: list[dict], config) -> int:
    """同一事务内替换当日快照与本小时快照；当日快照只留最新一批。"""
    if not rows:
        raise YoloError("实时快照为空，拒绝替换。")
    moment, stay_date = rows[0]["snapshot_time"], rows[0]["stay_date"]
    if any(row["hotel_id"] != config.hotel_id or row["source_platform"] != SOURCE_PLATFORM
           or row["snapshot_time"] != moment or row["stay_date"] != stay_date
           for row in rows):
        raise YoloError("实时快照的酒店、来源或营业日不一致，拒绝替换。")
    if len({row["pms_room_type_id"] for row in rows}) != len(rows):
        raise YoloError("房型标识重复，拒绝替换实时快照。")

    hourly = [{name: row[name] for name in HOURLY_COLUMNS} for row in rows]
    hour = rows[0]["snapshot_hour"]
    connection = mysql_connection(config)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT MAX(snapshot_time) FROM `{FORECAST_TABLE}` "
                "WHERE hotel_id=%s FOR UPDATE",
                (config.hotel_id,),
            )
            existing = cursor.fetchone()
            if existing and existing[0] and existing[0] > moment:
                raise YoloError("已有更新的实时快照，拒绝用较早数据覆盖。")

            cursor.execute(
                f"DELETE FROM `{FORECAST_TABLE}` WHERE hotel_id=%s",
                (config.hotel_id,),
            )
            cursor.executemany(
                f"INSERT INTO `{FORECAST_TABLE}` ({column_sql(FORECAST_COLUMNS)}) "
                f"VALUES ({placeholders(FORECAST_COLUMNS)})",
                [tuple(row[name] for name in FORECAST_COLUMNS) for row in rows],
            )

            cursor.execute(
                f"DELETE FROM `{HOURLY_TABLE}` "
                "WHERE hotel_id=%s AND source_platform=%s AND snapshot_hour=%s",
                (config.hotel_id, SOURCE_PLATFORM, hour),
            )
            cursor.executemany(
                f"INSERT INTO `{HOURLY_TABLE}` ({column_sql(HOURLY_COLUMNS)}) "
                f"VALUES ({placeholders(HOURLY_COLUMNS)})",
                [tuple(row[name] for name in HOURLY_COLUMNS) for row in hourly],
            )
            cleanup_rows(cursor, HOURLY_TABLE, hourly, config.hotel_id, SOURCE_PLATFORM)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    return len(rows)


# ---------------------------------------------------------------------------
# 采集入口
# ---------------------------------------------------------------------------


def collect(config, moment: datetime) -> dict:
    stay_date, start, end = business_window(moment)
    since = moment.date() - timedelta(days=ROOM_LOOKBACK_DAYS)

    type_ids, aliased = fetch_room_type_ids(config)
    rooms = fetch_rooms(config, since, (start, end))
    revenue, orphan, revenue_issues = fetch_revenue(config, start, end)
    rows, skipped_types, occupancy, issues = build_rows(rooms, type_ids, revenue, config, moment, stay_date)
    skipped_fees = [revenue.get(name, {}).get("room_revenue", Decimal("0")) for name in skipped_types]
    skipped_revenue = None if None in skipped_fees else rounded(sum(skipped_fees, Decimal("0")))
    incomplete = bool(issues.total or revenue_issues.total or not rows)
    dry_run = "--dry-run" in sys.argv
    written = 0 if dry_run or incomplete else sync_snapshot(rows, config)

    for message in issues.warnings() + revenue_issues.warnings():
        print(f"WARN {message}")
    if aliased:
        detail = "、".join(f"{name}→{ident}" for name, ident in sorted(aliased.items()))
        print(f"WARN 房型不在 T_RoomInApps，已按 room_type_aliases.json 的历史编号计入房态：{detail}")
    if skipped_types:
        detail = "、".join(f"{name}（{count} 间）" for name, count in sorted(skipped_types.items()))
        print(f"WARN 房型缺少有效标识：{detail}，请到余乐通更正这些房间的房型档案。")
    if incomplete:
        print("WARN 房态房量或房费不完整，保留上次预测及小时快照。")

    if orphan["orphan_count"]:
        print(f"WARN {orphan['orphan_count']} 笔房费关联不到入住单，"
              f"合计 {orphan['orphan_revenue']} 元未计入房型口径。")

    summary = {
        "report": "room_status",
        "source_platform": SOURCE_PLATFORM,
        "hotel_id": config.hotel_id,
        "business_date": stay_date.isoformat(),
        "snapshot_time": moment.isoformat(timespec="seconds"),
        "window": [start.isoformat(), end.isoformat()],
        "source_room_count": len(rooms),
        "room_count": int(sum(row["total_rooms"] for row in rows)),
        **occupancy,
        "sold_rooms": int(sum(row["occupied_rooms"] for row in rows)),
        "row_count": len(rows),
        "written": written,
        "dry_run": dry_run,
        "incomplete": incomplete,
        "skipped_rows": issues.total + revenue_issues.total,
        "skipped_detail": {**issues.summary(), "revenue": revenue_issues.summary()},
        "skipped_room_types": skipped_types,
        "skipped_room_count": sum(skipped_types.values()),
        "skipped_room_revenue": skipped_revenue,
        "alias_room_types": aliased,
        "orphan_revenue": orphan,
        "basis": "房量取近30天有房态记录或当前在住的房号；已售为在住或本营业日已排房预订；"
                 "房费为营业日05:00起累计实际值，"
                 "钟点房按0.5房晚折算；超预订余乐通无此概念，留空",
        "rows": rows,
    }
    save_output(SUMMARY_FILE, summary, config)
    return summary


def main() -> int:
    return report_main("room_status", collect, realtime=True)


if __name__ == "__main__":
    raise SystemExit(main())
