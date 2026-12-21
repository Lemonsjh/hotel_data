"""去呼呼 OTA 直连房型商品绑定快照，并按商品 ID 精确补齐缺失的统一房型映射。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sys

import pymysql
from pymysql.cursors import DictCursor

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "OTA采集服务")]
from OTA采集服务.bypms_auto_mapping import apply_plan, build_plan, load_mapping_inputs
from OTA采集服务.room_type_enrichment import backfill_pms_aliases
from quhuhu_pms.common import MAPPING_PLATFORM, SOURCE, check, env_credentials, now_shanghai, quhuhu_session

TABLE = "quhuhu_ota_room_mapping_snapshot"
CHANNELS = {"meituan": "美团酒店", "ctrip": "携程"}
CHANNEL_NAMES = {"meituan": "Meituan", "ctrip": "Ctrip"}
ROOM_TABLES = (
    "pms_room_type_forecast", "pms_room_type_hourly_status",
    "jl01_room_type_performance_daily", "jl11_room_type_classification",
    "rs01_room_revenue_daily", "jd01_booking_detail", "jd02_guest_stay_detail",
)
PLAN_OPTIONS = {
    "pms_platform": MAPPING_PLATFORM,
    "marker_prefix": "QUHUHU",
    "reject_shared_names": True,
    "native_id_pattern": r"[A-Za-z0-9_-]+",
    "preserve_room_ota": True,
}


def classify_channel(channel_code: str, channel_name: str = "") -> str | None:
    code = str(channel_code or "").strip()
    name = str(channel_name or "").strip()
    low = code.lower()
    if low.startswith("ctrip") or name == "携程":
        return "ctrip"
    if low.startswith("meituanhotel") or name == "美团酒店":
        return "meituan"
    return None


def parse_enabled_channels(payload) -> dict[str, list[str]]:
    items = (payload or {}).get("channels") if isinstance(payload, dict) else None
    check(isinstance(items, list), "去呼呼直连渠道列表返回格式无效")
    result: dict[str, list[str]] = {ch: [] for ch in CHANNELS}
    for item in items:
        if not isinstance(item, dict) or not item.get("enabled"):
            continue
        code = str(item.get("channelCode") or "").strip()
        side = classify_channel(code, item.get("channelName") or "")
        if side and code and code not in result[side]:
            result[side].append(code)
    return result


def parse_channel_bindings(payload, channel_code: str) -> list[dict]:
    pms_rts = (payload or {}).get("pmsRoomTypes") if isinstance(payload, dict) else None
    check(isinstance(pms_rts, list), f"去呼呼直连渠道 {channel_code} 未返回房型列表")
    bindings: dict[tuple[str, str], dict] = {}
    for rt in pms_rts:
        if not isinstance(rt, dict):
            continue
        pms_id = str(rt.get("pmsRoomTypeCode") or "").strip()
        pms_name = str(rt.get("pmsRoomTypeName") or "").strip()
        check(bool(pms_id) and bool(pms_name), f"去呼呼直连渠道 {channel_code} 缺少 PMS 房型编码或名称")
        for ch in rt.get("channelRoomTypes") or []:
            if not isinstance(ch, dict):
                continue
            prod_id = str(ch.get("channelRoomTypeCode") or "").strip()
            prod_name = str(ch.get("channelRoomTypeName") or "").strip()
            if not prod_id:
                continue
            item = {
                "pms_room_type_id": pms_id,
                "pms_room_type_name": pms_name,
                "channel_code": str(ch.get("channelCode") or channel_code).strip(),
                "channel_hotel_id": str(ch.get("channelHotelCode") or "").strip(),
                "ota_product_id": prod_id,
                "ota_product_name": prod_name,
            }
            key = (pms_id, prod_id)
            check(bindings.setdefault(key, item) == item, f"去呼呼直连渠道 {channel_code} 返回冲突绑定 {key}")
    return list(bindings.values())


def read_snapshots(connection, hotel_id: str, hotel_code: str | None = None) -> dict[str, tuple]:
    try:
        with connection.cursor() as cursor:
            if hotel_code:
                cursor.execute(
                    f"SELECT channel, snapshot_time, bindings FROM `{TABLE}` WHERE hotel_id=%s AND hotel_code=%s",
                    (hotel_id, hotel_code),
                )
            else:
                cursor.execute(
                    f"SELECT channel, snapshot_time, bindings FROM `{TABLE}` WHERE hotel_id=%s",
                    (hotel_id,),
                )
            return {channel: (stamp, json.loads(bindings)) for channel, stamp, bindings in cursor.fetchall()}
    except pymysql.ProgrammingError as exc:
        if exc.args and exc.args[0] == 1146:
            return {}
        raise


def store_snapshot(connection, hotel_id: str, hotel_code: str, channel: str, snapshot, bindings: list[dict]) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            f"""INSERT INTO `{TABLE}` (hotel_id, channel, hotel_code, snapshot_time, bindings)
                VALUES (%s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    hotel_code=IF(snapshot_time<=VALUES(snapshot_time), VALUES(hotel_code), hotel_code),
                    bindings=IF(snapshot_time<=VALUES(snapshot_time), VALUES(bindings), bindings),
                    snapshot_time=GREATEST(snapshot_time, VALUES(snapshot_time))""",
            (hotel_id, channel, hotel_code, snapshot, json.dumps(bindings, ensure_ascii=False)),
        )
    connection.commit()


def resolve_verified_inputs(snapshots: dict, goods: dict[str, list[dict]], today) -> tuple[list[dict], dict[str, str]]:
    """通过 OTA 商品表的 ota_product_id 精确反查规范 ota_room_type_id 和 room_type_name。"""
    product_index: dict[str, dict[str, set[tuple[str, str]]]] = {}
    for side, items in (goods or {}).items():
        by_prod: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for item in items:
            pid = str(item.get("ota_product_id") or "").strip()
            rid = str(item.get("ota_room_type_id") or "").strip()
            rname = str(item.get("room_type_name") or "").strip()
            if pid and rid and rname:
                by_prod[pid].add((rid, rname))
        product_index[side] = by_prod

    names_by_id: dict[str, set[str]] = defaultdict(set)
    unit_relations: dict[tuple[str, str], dict] = {}
    for side, (stamp, bindings) in (snapshots or {}).items():
        if side not in CHANNEL_NAMES or stamp.date() != today:
            continue
        by_prod = product_index.get(side) or {}
        for row in bindings:
            pms_id = str(row.get("pms_room_type_id") or "").strip()
            pms_name = str(row.get("pms_room_type_name") or "").strip()
            prod_id = str(row.get("ota_product_id") or "").strip()
            if not (pms_id and pms_name and prod_id):
                continue
            names_by_id[pms_id].add(pms_name)
            matched = by_prod.get(prod_id)
            if not matched or len(matched) != 1:
                continue
            ota_room_id, ota_room_name = next(iter(matched))
            entry = unit_relations.setdefault(
                (side, ota_room_id),
                {"pms": set(), "ota_names": set()},
            )
            entry["pms"].add((pms_id, pms_name))
            entry["ota_names"].add(ota_room_name)

    master = {pid: next(iter(names)) for pid, names in names_by_id.items() if len(names) == 1}
    rows: list[dict] = []
    for (side, ota_room_id), entry in sorted(unit_relations.items()):
        if len(entry["ota_names"]) != 1:
            continue
        ota_room_name = next(iter(entry["ota_names"]))
        rel_count = len(entry["pms"])
        for pms_id, pms_name in sorted(entry["pms"]):
            rows.append({
                "channel": CHANNEL_NAMES[side],
                "relation_id": pms_id,
                "bypms_room_type_name": pms_name,
                "relation_count": rel_count,
                "channel_unit_id": ota_room_id,
                "channel_unit_name": ota_room_name,
            })
    return rows, master


def synchronize_mappings(connection, hotel_id: str, hotel_name: str, ota_hotels: dict[str, str], snapshots: dict, today) -> dict[str, int]:
    try:
        with connection.cursor(DictCursor) as cur:
            existing, goods = load_mapping_inputs(cur, hotel_id, optional_goods=True, lock=True)
            rows, master = resolve_verified_inputs(snapshots, goods, today)
            if not rows:
                connection.commit()
                return {}
            plan = build_plan(rows, existing, goods, master, **PLAN_OPTIONS)
            changes = sum(len(plan[k]) for k in ("aliases", "bases", "renames", "products"))
            if changes:
                apply_plan(cur, hotel_id, hotel_name, ota_hotels, plan,
                           pms_platform=MAPPING_PLATFORM, marker_prefix="QUHUHU")
            backfilled = backfill_pms_aliases(cur, hotel_id, SOURCE, ROOM_TABLES) if plan["aliases"] else 0
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return {**{kind: len(entries) for kind, entries in plan.items()}, "backfilled": backfilled}


def refresh(
    connection,
    hotel_id: str,
    username: str,
    password: str,
    configured_name: str,
    *,
    force: bool = False,
    dry_run: bool = False,
) -> tuple[dict[str, int], dict[str, str], str, str]:
    check(bool(hotel_id and username and password), "请配置酒店 ID 及去呼呼账号和密码")
    now = now_shanghai()
    if not (force or dry_run) and now.hour < 5:
        return {}, {}, configured_name, ""
    previous = {} if (force or dry_run or connection is None) else read_snapshots(connection, hotel_id)
    need_fetch = force or dry_run or any(
        ch not in previous or previous[ch][0].date() != now.date()
        for ch in CHANNELS
    )
    if not need_fetch:
        return {}, {}, configured_name, ""

    updated: dict[str, int] = {}
    errors: dict[str, str] = {}
    with quhuhu_session(username, password, configured_name) as (hotel_name, api):
        hotel_no = str(getattr(api, "hotel_no", "") or "").strip()
        check(bool(hotel_no), "去呼呼登录未获取到门店编号 hotelNo")
        enabled = parse_enabled_channels(
            api("GET", "/exd/channelInfo/v1/listRoomStatusChannel.do", label="直连渠道列表")
        )
        for side, label in CHANNELS.items():
            snapshot = now_shanghai()
            if not (force or dry_run) and side in previous and previous[side][0].date() == snapshot.date():
                continue
            try:
                codes = enabled.get(side) or []
                bindings: list[dict] = []
                for code in codes:
                    raw = api(
                        "GET", "/exd/directSelling/roomType/v2/listRoomType.do",
                        params={"channelCode": code}, label=f"直连房型({label})",
                    )
                    bindings.extend(parse_channel_bindings(raw, code))
                if not dry_run:
                    store_snapshot(connection, hotel_id, hotel_no, side, snapshot, bindings)
                updated[label] = len(bindings)
            except (RuntimeError, ValueError, pymysql.MySQLError) as exc:
                if connection:
                    connection.rollback()
                errors[label] = str(exc) if isinstance(exc, (RuntimeError, ValueError)) else "保存直连映射失败"
    return updated, errors, hotel_name, hotel_no


def refresh_and_map(
    connection,
    hotel_id: str,
    username: str,
    password: str,
    configured_name: str,
    ota_hotels: dict[str, str],
    *,
    force: bool = False,
) -> tuple[dict[str, int], dict[str, str], dict[str, int]]:
    updated, errors, hotel_name, hotel_no = refresh(
        connection, hotel_id, username, password, configured_name, force=force,
    )
    stats: dict[str, int] = {}
    now = now_shanghai()
    if force or now.hour >= 5:
        try:
            snapshots = read_snapshots(connection, hotel_id, hotel_no or None)
            stats = synchronize_mappings(
                connection, hotel_id, hotel_name or configured_name, ota_hotels, snapshots, now.date(),
            )
        except (ValueError, pymysql.MySQLError) as exc:
            connection.rollback()
            errors["统一房型映射"] = str(exc) if isinstance(exc, ValueError) else "保存统一房型映射失败"
    return updated, errors, stats


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只读验证直连绑定，不写入数据库")
    parser.add_argument("--force", action="store_true", help="立即刷新直连绑定并补齐缺失映射")
    args = parser.parse_args(argv)
    hotel_id, username, password, configured_name = env_credentials()
    stats: dict[str, int] = {}
    try:
        if args.dry_run:
            updated, errors, _, _ = refresh(None, hotel_id, username, password, configured_name, dry_run=True)
        elif not args.force and now_shanghai().hour < 5:
            updated, errors = {}, {}
        else:
            from ota_mysql_writer import connect_mysql
            with closing(connect_mysql()) as connection:
                ota_hotels = {
                    "meituan": os.getenv("MEITUAN_HOTEL_NAME", "").strip(),
                    "ctrip": os.getenv("CTRIP_HOTEL_NAME", "").strip(),
                }
                updated, errors, stats = refresh_and_map(
                    connection, hotel_id, username, password, configured_name, ota_hotels, force=args.force,
                )
    except (RuntimeError, ValueError, pymysql.MySQLError) as exc:
        msg = str(exc) if isinstance(exc, (RuntimeError, ValueError)) else "去呼呼直连映射数据库不可用"
        print(f"去呼呼直连映射失败：{msg}", file=sys.stderr)
        return 1

    for label, count in updated.items():
        print(f"去呼呼{label}直连映射{'验证' if args.dry_run else '更新'}完成，{count} 条")
    for label, error in errors.items():
        print(f"去呼呼{label}直连映射失败：{error}", file=sys.stderr)
    if any(stats.values()):
        print(f"去呼呼统一房型映射：{stats}")
    if not updated and not errors and not any(stats.values()):
        print("SKIP [quhuhu_ota_mapping] 去呼呼直连映射未到 05:00 或今日已更新")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
