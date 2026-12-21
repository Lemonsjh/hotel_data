"""在现有房型映射页展示去呼呼直连快照并支持手动刷新补齐（不影响人工映射）。"""
from __future__ import annotations

from contextlib import closing
from html import escape
from urllib.parse import urlencode

import pymysql

from mysql_connection import connect_mysql
import runner
from quhuhu_pms import ota_mapping_report as mapping


def _load_goods_names(connection, hotel_id: str) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {"meituan": {}, "ctrip": {}}
    for side, table in (("meituan", "meituan_ota_goods_price_mapping"),
                        ("ctrip", "ctrip_ota_goods_price_mapping")):
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"SELECT ota_product_id, room_type_name FROM `{table}` "
                    "WHERE hotel_id=%s AND ota_product_id IS NOT NULL AND room_type_name IS NOT NULL",
                    (hotel_id,),
                )
                for pid, rname in cursor.fetchall():
                    pid_s, rname_s = str(pid or "").strip(), str(rname or "").strip()
                    if pid_s and rname_s:
                        result[side][pid_s] = rname_s
        except pymysql.ProgrammingError as exc:
            if not exc.args or exc.args[0] != 1146:
                raise
    return result


def load(settings: dict) -> dict:
    config = settings.get("mysql") or {}
    hotel_id = runner.internal_hotel_id(settings, "quhuhu")
    if not config.get("database") or not hotel_id:
        return {}
    with closing(connect_mysql(config)) as connection:
        snapshots = mapping.read_snapshots(connection, hotel_id)
        if not snapshots:
            return {}
        goods_names = _load_goods_names(connection, hotel_id)
    enriched = {}
    for side, (stamp, bindings) in snapshots.items():
        by_prod = goods_names.get(side) or {}
        enriched[side] = (
            stamp,
            [{**row, "ota_room_type_name": by_prod.get(str(row.get("ota_product_id") or ""), "")}
             for row in bindings],
        )
    return enriched


def selected_binding(snapshots: dict, params) -> tuple[str, dict] | None:
    channel = params.get("direct_channel")
    key = (params.get("direct_pms"), params.get("direct_id"))
    for row in snapshots.get(channel, (None, []))[1]:
        if (row.get("pms_room_type_name"), row.get("ota_product_id")) == key:
            return channel, row
    return None


def suggest(item: dict, snapshots: dict, selected: tuple[str, dict]) -> None:
    """只补空字段，且仅使用经 OTA 商品表反查确认的标准房型名。"""
    channel, binding = selected
    room_name = binding["pms_room_type_name"]
    item["pms_room_type_name"] = room_name
    for side, (_, bindings) in snapshots.items():
        field = f"{side}_room_type_name"
        if item.get(field):
            continue
        if side == channel and binding.get("ota_room_type_name"):
            item[field] = binding["ota_room_type_name"]
            continue
        names = {
            r["ota_room_type_name"] for r in bindings
            if r.get("pms_room_type_name") == room_name and r.get("ota_room_type_name")
        }
        if len(names) == 1:
            item[field] = next(iter(names))


def render(snapshots: dict) -> str:
    sections = []
    for channel, (stamp, bindings) in snapshots.items():
        label = mapping.CHANNELS.get(channel, channel)
        rows = []
        for item in bindings:
            pms_name = str(item.get("pms_room_type_name") or "")
            prod_id = str(item.get("ota_product_id") or "")
            prod_name = str(item.get("ota_product_name") or "")
            ota_room = str(item.get("ota_room_type_name") or "")
            if ota_room:
                link = urlencode({"direct_channel": channel, "direct_pms": pms_name, "direct_id": prod_id})
                action = f"<a href='/room-mappings?{escape(link, quote=True)}'>用于映射</a>"
                ota_cell = f"{escape(ota_room)}<br><span class='muted'>{escape(prod_name)}</span>"
            else:
                action = "<span class='muted'>待采集 OTA 商品</span>"
                ota_cell = escape(prod_name)
            rows.append(
                f"<tr><td>{escape(pms_name)}</td><td>{ota_cell}</td>"
                f"<td>{escape(prod_id)}</td><td>{action}</td></tr>"
            )
        table = (
            "<div class='table-wrap'><table><tr><th>去呼呼房型</th><th>OTA 房型 / 直连商品</th>"
            "<th>OTA 商品 ID</th><th>操作</th></tr>" + "".join(rows) + "</table></div>"
        ) if rows else ""
        sections.append(f"<details><summary>{escape(label)} · {len(bindings)} 条 · {stamp:%Y-%m-%d %H:%M}</summary>{table}</details>")
    content = "".join(sections) or '<p class="muted">暂无直连快照</p>'
    return (
        "<section class='panel'><div class='panel-heading'><div>"
        "<h2 style='margin:0 0 4px'>去呼呼直连映射</h2>"
        "<div class='muted'>仅自动补充缺失映射，绝不覆盖手动保存或修改过的映射关系。</div>"
        "</div><form method='post' action='/room-mappings/quhuhu/refresh'>"
        "<button type='submit'>刷新去呼呼直连映射</button></form></div>"
        f"{content}</section>"
    )


def refresh(settings: dict):
    from collection_schema import ensure_tables

    config = settings.get("mysql") or {}
    quhuhu = settings.get("quhuhu") or {}
    hotel_id = runner.internal_hotel_id(settings, "quhuhu")
    username = str(quhuhu.get("username") or "").strip()
    password = str(quhuhu.get("password") or "")
    if not (hotel_id and username and password and config.get("database")):
        raise ValueError("请配置酒店 ID 和目标库，并在配置页填写去呼呼账号和密码")
    ensure_tables(config, {mapping.TABLE, "hotel_room_type_mapping"})
    with closing(connect_mysql(config)) as connection:
        return mapping.refresh_and_map(
            connection,
            hotel_id,
            username,
            password,
            str(quhuhu.get("hotel_name") or "").strip(),
            {side: str((settings.get(side) or {}).get("hotel_name") or "").strip() for side in mapping.CHANNELS},
            force=True,
        )
