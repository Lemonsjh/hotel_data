"""在现有房型映射表单中使用选住直连绑定。"""

from contextlib import closing
from html import escape
from urllib.parse import urlencode

from mysql_connection import connect_mysql
import runner
from xuanzhu_pms import xuanzhu_ota_mapping as mapping


def load(settings):
    config = settings.get("mysql") or {}
    hotel_code = (settings.get("xuanzhu") or {}).get("hotel_code")
    if not config.get("database") or not hotel_code:
        return {}
    with closing(connect_mysql(config)) as connection:
        return mapping.read_snapshots(connection, runner.internal_hotel_id(settings, "xuanzhu"), hotel_code)


def selected_binding(snapshots, params):
    channel = params.get("direct_channel")
    pms_name = params.get("direct_pms")
    ota_id = params.get("direct_id")
    for binding in snapshots.get(channel, (None, []))[1]:
        if binding["pms_room_type_name"] == pms_name and binding["ota_room_type_id"] == ota_id:
            return channel, binding
    return None


def suggest(item, snapshots, selected):
    """只补空字段。选中的渠道保留所选 OTA 房型，另一侧须只有一个绑定。"""
    channel, binding = selected
    room_name = binding["pms_room_type_name"]
    item["pms_room_type_name"] = room_name
    for side, (_, bindings) in snapshots.items():
        field = f"{side}_room_type_name"
        if item.get(field):
            continue
        candidates = [row for row in bindings if row["pms_room_type_name"] == room_name]
        if side == channel:
            item[field] = binding["ota_room_type_name"]
        elif len(candidates) == 1:
            item[field] = candidates[0]["ota_room_type_name"]


def render(snapshots):
    sections = []
    for channel, (stamp, bindings) in snapshots.items():
        label = mapping.CHANNELS[channel][0]
        rows = []
        for item in bindings:
            pms_name, ota_name, ota_id = (item[key] for key in
                                         ("pms_room_type_name", "ota_room_type_name", "ota_room_type_id"))
            link = urlencode({"direct_channel": channel, "direct_pms": pms_name, "direct_id": ota_id})
            rows.append(f"<tr><td>{escape(pms_name)}</td><td>{escape(ota_name)}</td><td>{escape(ota_id)}</td>"
                        f"<td><a href='/room-mappings?{escape(link, quote=True)}'>用于映射</a></td></tr>")
        table = ("<div class='table-wrap'><table><tr><th>选住房型</th><th>OTA 房型</th><th>OTA 房型 ID</th><th>操作</th></tr>"
                 + "".join(rows) + "</table></div>") if rows else ""
        sections.append(f"<details><summary>{label} · {len(bindings)} 条 · {stamp:%Y-%m-%d %H:%M}</summary>{table}</details>")
    return f"""
    <section class="panel">
      <div class="panel-heading">
        <h2>选住直连映射</h2>
        <form method="post" action="/room-mappings/xuanzhu/refresh">
          <button type="submit">刷新选住直连映射</button>
        </form>
      </div>
      {''.join(sections) or '<p class="muted">暂无直连快照</p>'}
    </section>
    """


def refresh(settings):
    from collection_schema import ensure_tables

    config = settings.get("mysql") or {}
    xuanzhu = settings.get("xuanzhu") or {}
    hotel_id = runner.internal_hotel_id(settings, "xuanzhu")
    hotel_code, cookie = xuanzhu.get("hotel_code"), xuanzhu.get("cookie")
    if not (hotel_id and hotel_code and cookie and config.get("database")):
        raise ValueError("请配置酒店 ID 和目标库，并在配置页登录选住 PMS")
    ensure_tables(config, {mapping.TABLE, "hotel_room_type_mapping"})
    with closing(connect_mysql(config)) as connection:
        return mapping.refresh_and_map(
            connection, hotel_id, hotel_code, cookie, xuanzhu.get("hotel_name") or "",
            {channel: (settings.get(channel) or {}).get("hotel_name") or "" for channel in mapping.CHANNELS},
            force=True,
        )
