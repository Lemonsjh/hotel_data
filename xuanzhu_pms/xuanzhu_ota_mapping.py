"""选住美团 EB、携程直连房型的最新绑定快照。"""

import argparse
from contextlib import closing
from html import unescape
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import sys

import pymysql
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "OTA采集服务")]
from xuanzhu_pms.auto_room_mapping import synchronize
from xuanzhu_pms.xuanzhu_room_status import ADMIN, ADMIN_HOST, now_shanghai, read_admin_page, request


TABLE = "xuanzhu_ota_room_mapping_snapshot"
CHANNELS = {
    "meituan": ("美团", "/admin/do/eb/meituan/roomTypeList", "美团房型", "美团侧房型ID", "状态", "已匹配"),
    "ctrip": ("携程", "/admin/do/ota/ctrip/directConnectionApply", "携程房型", "携程房型ID", "携程匹配状态", "直连成功"),
}
UNBOUND = {"", "未匹配", "未关联", "未直连", "已解绑", "直连失败", "已停用"}


def cell_text(value):
    return " ".join(unescape(re.sub(r"<[^>]*>", "", value)).split())


def parse_bindings(html, channel):
    label, _, ota_name, ota_id, state, bound = CHANNELS[channel]
    if re.search(r'<(?:ul|div)\b[^>]*\bclass=["\x27][^"\x27]*\bpagination\b', html, re.I):
        raise ValueError(f"{label}直连房型列表出现分页，本轮保留旧快照")
    tables = []
    for table in re.findall(r"<table\b[^>]*>(.*?)</table>", html, re.I | re.S):
        headers = [cell_text(text) for text in re.findall(r"<th\b[^>]*>(.*?)</th>", table, re.I | re.S)]
        required = ("选住房型", ota_name, ota_id, state)
        if all(headers.count(name) == 1 for name in required):
            tables.append((table, headers, [headers.index(name) for name in required]))
    if len(tables) != 1:
        raise ValueError(f"{label}直连未返回完整房型绑定表")
    table, headers, indexes = tables[0]
    body = re.search(r"<tbody\b[^>]*>(.*?)</tbody>", table, re.I | re.S)
    if body is None:
        raise ValueError(f"{label}直连房型表缺少数据区")

    bindings = {}
    for attrs, row in re.findall(r"<tr\b([^>]*)>(.*?)</tr>", body[1], re.I | re.S):
        cells = [cell_text(text) for text in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.I | re.S)]
        if len(cells) == 1 and cells[0] in {"暂无数据", "暂无记录", "没有数据"}:
            continue
        if len(cells) != len(headers):
            raise ValueError(f"{label}直连房型绑定行不完整")
        pms_name, channel_name, channel_id, status = (cells[index] for index in indexes)
        if status in UNBOUND:
            if not status and channel_id:
                raise ValueError(f"{label}直连房型 ID 缺少匹配状态")
            continue
        if status != bound or not pms_name or not channel_name or not channel_id.isascii() or not channel_id.isdecimal():
            raise ValueError(f"{label}直连返回无法确认的房型绑定")
        if channel == "ctrip":
            ids = set(re.findall(r'\bdata-value=["\x27](\d+)["\x27]', attrs))
        else:
            ids = set(re.findall(r"""deleteMapping\(['"]\d+['"]\s*,\s*['"](\d+)['"]""", row))
            ids.update(re.findall(r"""addUpgrade\(['"](\d+)['"]\s*,""", row))
        if len(ids) != 1:
            raise ValueError(f"{label}直连未返回可确认的选住房型 ID")
        pms_id = ids.pop()
        item = {"pms_room_type_id": pms_id, "pms_room_type_name": pms_name,
                "ota_room_type_name": channel_name, "ota_room_type_id": channel_id}
        key = (pms_name, channel_id)
        if key in bindings and bindings[key] != item:
            raise ValueError(f"{label}直连同一绑定返回了不同房型名称")
        bindings[key] = item
    return list(bindings.values())


def fetch_bindings(channel, cookie, hotel_code):
    with requests.Session() as session:
        for name, item in SimpleCookie(cookie).items():
            session.cookies.set(name, item.value, domain=ADMIN_HOST)
        response = request(session, "GET", ADMIN + CHANNELS[channel][1], allow_redirects=False)
    read_admin_page(response.text, hotel_code)
    return parse_bindings(response.text, channel)


def read_snapshots(connection, hotel_id, hotel_code):
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT channel, snapshot_time, bindings FROM {TABLE} WHERE hotel_id=%s AND hotel_code=%s",
                           (hotel_id, hotel_code))
            return {channel: (stamp, json.loads(bindings)) for channel, stamp, bindings in cursor.fetchall()}
    except pymysql.ProgrammingError as exc:
        if exc.args and exc.args[0] == 1146:
            return {}
        raise


def store_snapshot(connection, hotel_id, hotel_code, channel, snapshot, bindings):
    with connection.cursor() as cursor:
        cursor.execute(
            f"""INSERT INTO {TABLE} (hotel_id, channel, hotel_code, snapshot_time, bindings)
                VALUES (%s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    hotel_code=IF(snapshot_time<=VALUES(snapshot_time), VALUES(hotel_code), hotel_code),
                    bindings=IF(snapshot_time<=VALUES(snapshot_time), VALUES(bindings), bindings),
                    snapshot_time=GREATEST(snapshot_time, VALUES(snapshot_time))""",
            (hotel_id, channel, hotel_code, snapshot, json.dumps(bindings, ensure_ascii=False)),
        )
    connection.commit()


def refresh(connection, hotel_id, hotel_code, cookie, *, force=False, dry_run=False):
    if not (hotel_id and hotel_code and cookie):
        raise ValueError("请配置酒店 ID，并在配置页登录选住 PMS")
    if not (force or dry_run) and now_shanghai().hour < 5:
        return {}, {}
    previous = {} if force or dry_run else read_snapshots(connection, hotel_id, hotel_code)
    updated, errors = {}, {}
    for channel, (label, *_) in CHANNELS.items():
        snapshot = now_shanghai()
        if (channel in previous and previous[channel][0].date() == snapshot.date()
                and all(row.get("pms_room_type_id") for row in previous[channel][1])):
            continue
        try:
            bindings = fetch_bindings(channel, cookie, hotel_code)
            if not dry_run:
                store_snapshot(connection, hotel_id, hotel_code, channel, snapshot, bindings)
            updated[label] = len(bindings)
        except ValueError as error:
            if connection:
                connection.rollback()
            errors[label] = str(error)
        except pymysql.MySQLError:
            connection.rollback()
            errors[label] = "保存直连映射失败"
    return updated, errors


def refresh_and_map(connection, hotel_id, hotel_code, cookie, hotel_name, ota_hotels, *, force=False):
    updated, errors = refresh(connection, hotel_id, hotel_code, cookie, force=force)
    stats = {}
    now = now_shanghai()
    if force or now.hour >= 5:
        try:
            snapshots = read_snapshots(connection, hotel_id, hotel_code)
            stats = synchronize(connection, hotel_id, hotel_name, ota_hotels, snapshots, now.date())
        except (ValueError, pymysql.MySQLError) as error:
            connection.rollback()
            errors["统一房型映射"] = str(error) if isinstance(error, ValueError) else "保存统一房型映射失败"
    return updated, errors, stats


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只验证两个渠道的绑定")
    parser.add_argument("--force", action="store_true", help="立即刷新两个渠道")
    args = parser.parse_args(argv)
    hotel_id = os.getenv("HOTEL_ID", "").strip()
    hotel_code = os.getenv("XUANZHU_HOTEL_CODE", "").strip()
    cookie = os.getenv("XUANZHU_COOKIE", "").strip()
    stats = {}
    try:
        if args.dry_run:
            updated, errors = refresh(None, hotel_id, hotel_code, cookie, dry_run=True)
        elif not args.force and now_shanghai().hour < 5:
            updated, errors = {}, {}
        else:
            from ota_mysql_writer import connect_mysql

            with closing(connect_mysql()) as connection:
                updated, errors, stats = refresh_and_map(
                    connection, hotel_id, hotel_code, cookie, os.getenv("XUANZHU_HOTEL_NAME", ""),
                    {"meituan": os.getenv("MEITUAN_HOTEL_NAME", ""), "ctrip": os.getenv("CTRIP_HOTEL_NAME", "")},
                    force=args.force,
                )
    except (ValueError, pymysql.MySQLError) as error:
        print(f"选住直连映射失败：{error}" if isinstance(error, ValueError) else "选住直连映射数据库不可用", file=sys.stderr)
        return 1
    for label, count in updated.items():
        print(f"选住{label}直连映射{('验证' if args.dry_run else '更新')}完成，{count} 条")
    for label, error in errors.items():
        print(f"选住{label}直连映射失败：{error}", file=sys.stderr)
    if any(stats.values()):
        print(f"选住统一房型映射：{stats}")
    if not updated and not errors and not any(stats.values()):
        print("SKIP [ota_mapping] 选住直连映射未到 05:00 或今日已更新")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
