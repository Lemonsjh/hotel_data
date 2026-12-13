from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "OTA采集服务"))
import collection_schema
import room_mappings
import xuanzhu_mapping_view as view
from xuanzhu_pms import xuanzhu_ota_mapping as mapping
from xuanzhu_pms import auto_room_mapping as auto


NOW = datetime(2026, 12, 11, 8)
CT = {"pms_room_type_name": "家庭房", "pms_room_type_id": "101",
      "ota_room_type_name": "携程家庭房", "ota_room_type_id": "321"}
MT = {"pms_room_type_name": "家庭房", "pms_room_type_id": "101",
      "ota_room_type_name": "美团家庭房", "ota_room_type_id": "123"}


def report(rows):
    return ("<table><thead><tr><th>选住房型</th><th>携程房型</th>"
            "<th>携程房型ID</th><th>携程匹配状态</th></tr></thead><tbody>"
            + "".join('<tr data-value="101">' + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
            + "</tbody></table>")


class XuanzhuOTAMappingTests(unittest.TestCase):
    def test_preserves_multiple_ota_bindings_and_skips_unbound_rows(self):
        html = report([
            ("家庭房", "携程家庭房", "321", "直连成功"),
            ("家庭房", "家庭房 含早", "322", "直连成功"),
            ("待匹配", "", "", ""),
        ])
        rows = mapping.parse_bindings(html, "ctrip")
        self.assertEqual(rows[0], CT)
        self.assertEqual([row["ota_room_type_id"] for row in rows], ["321", "322"])
        self.assertEqual(mapping.parse_bindings(report([]), "ctrip"), [])
        for invalid in (html.replace("</tbody>", ""), html + '<ul class="pagination">',
                        html.replace('data-value="101"', "")):
            with self.assertRaises(ValueError):
                mapping.parse_bindings(invalid, "ctrip")

    def test_success_and_retry_are_independent_per_channel(self):
        connection = Mock()
        with patch.object(mapping, "now_shanghai", return_value=NOW), \
             patch.object(mapping, "read_snapshots", side_effect=[{}, {"meituan": (NOW, [MT])}]), \
             patch.object(mapping, "fetch_bindings", side_effect=[[MT], ValueError("请求失败"), [CT]]) as fetch, \
             patch.object(mapping, "store_snapshot") as store:
            self.assertEqual(mapping.refresh(connection, "hotel", "100", "session=test"),
                             ({"美团": 1}, {"携程": "请求失败"}))
            self.assertEqual(mapping.refresh(connection, "hotel", "100", "session=test"), ({"携程": 1}, {}))
        self.assertEqual([call.args[0] for call in fetch.call_args_list], ["meituan", "ctrip", "ctrip"])
        self.assertEqual([call.args[3] for call in store.call_args_list], ["meituan", "ctrip"])
        connection.rollback.assert_called_once()

    def test_mapping_form_keeps_user_values_and_only_fills_missing_channel(self):
        snapshots = {"meituan": (NOW, [MT]), "ctrip": (NOW, [CT])}
        selected = view.selected_binding(snapshots, {
            "direct_channel": "meituan", "direct_pms": "家庭房", "direct_id": "123",
        })
        item = {"meituan_room_type_name": "手动美团房型"}
        view.suggest(item, snapshots, selected)
        self.assertEqual(item["meituan_room_type_name"], "手动美团房型")
        self.assertEqual(item["ctrip_room_type_name"], "携程家庭房")

    def test_manual_button_reports_partial_refresh(self):
        app = Flask(__name__)
        room_mappings.register(app, lambda title, body, key: body)
        settings = {"pms": {"provider": "xuanzhu"}}
        with patch.object(room_mappings.runner, "load_settings", return_value=settings), \
             patch.object(view, "refresh", return_value=({"美团": 7}, {"携程": "请求失败"}, {"aliases": 1})):
            response = app.test_client().post("/room-mappings/xuanzhu/refresh")
        self.assertEqual(response.status_code, 302)
        self.assertIn("notice=", response.location)
        self.assertIn("error=", response.location)

    def test_mapping_page_can_fill_a_form_from_selected_snapshot(self):
        app = Flask(__name__)
        room_mappings.register(app, lambda title, body, key: body)
        settings = {"pms": {"provider": "xuanzhu"}, "hotel": {"hotel_id": "test"}}
        with patch.object(room_mappings.runner, "load_settings", return_value=settings), \
             patch.object(view, "load", return_value={"meituan": (NOW, [MT]), "ctrip": (NOW, [CT])}), \
             patch.object(room_mappings.store, "list_pms_mapping_rows", return_value=[]), \
             patch.object(room_mappings.store, "room_options", return_value=([], [], [], [])):
            response = app.test_client().get("/room-mappings", query_string={
                "direct_channel": "meituan", "direct_pms": "家庭房", "direct_id": "123",
            })
        html = response.get_data(as_text=True)
        self.assertIn("刷新选住直连映射", html)
        self.assertIn("<option value='家庭房' selected>", html)
        self.assertIn("<option value='美团家庭房' selected>", html)
        self.assertIn("value='携程家庭房'", html)

    def test_pms_id_is_used_for_new_groups_and_manual_id_is_kept(self):
        snapshots = {"meituan": (NOW, [MT]), "ctrip": (NOW, [CT])}
        rows, master = auto.verified_inputs(snapshots, NOW.date())
        plan = auto.build_plan(rows, [], {}, master, reject_shared_names=True, **auto.PLAN_OPTIONS)
        self.assertEqual(plan["aliases"], [("101", "家庭房", "101")])
        self.assertEqual({r[2] for r in plan["bases"]}, {"meituan", "ctrip"})
        manual = {"source_platform": "pms_xuanzhu", "source_room_type_name": "家庭房", "source_product_id": "",
                  "room_type_id": "MANUAL01", "mapping_status": "CONFIRMED", "is_active": 1}
        plan = auto.build_plan(rows, [manual], {}, master, reject_shared_names=True, **auto.PLAN_OPTIONS)
        self.assertFalse(plan["aliases"])
        self.assertEqual({r[0] for r in plan["bases"]}, {"MANUAL01"})

    def test_task_schema_has_snapshot(self):
        specs = [("xuanzhu", Path(mapping.__file__), [])]
        self.assertIn(mapping.TABLE, collection_schema.required_tables("pms_fetch", specs))
        self.assertIn(mapping.TABLE, collection_schema.table_definitions())
