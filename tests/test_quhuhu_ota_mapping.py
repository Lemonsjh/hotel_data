from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "OTA采集服务")]

import collection_schema
import quhuhu_mapping_view as view
import room_mappings
from OTA采集服务.bypms_auto_mapping import build_plan
from quhuhu_pms import ota_mapping_report as mapping


NOW = datetime(2026, 12, 20, 10, 0)
CT_BINDINGS = [
    {
        "pms_room_type_id": "T25062528799558467",
        "pms_room_type_name": "180°云际观景双床房",
        "channel_code": "Ctrip_Mix_1",
        "channel_hotel_id": "132517036",
        "ota_product_id": "1751899377",
        "ota_product_name": "180°云际观景双床房<双早>",
    },
    {
        "pms_room_type_id": "T25062528799558467",
        "pms_room_type_name": "180°云际观景双床房",
        "channel_code": "Ctrip_Mix_1",
        "channel_hotel_id": "132517036",
        "ota_product_id": "1754450753",
        "ota_product_name": "180°云际观景双床房<无早>",
    },
]
MT_BINDINGS = [
    {
        "pms_room_type_id": "T25062528799558467",
        "pms_room_type_name": "180°云际观景双床房",
        "channel_code": "MeituanHotel_EB2",
        "channel_hotel_id": "517342790",
        "ota_product_id": "2691650969",
        "ota_product_name": "180云际观景双床房-不含早-...尾标",
    },
]
GOODS = {
    "ctrip": [
        {"ota_room_type_id": "88001", "room_type_name": "180°云际观景双床房「亲子」",
         "ota_product_id": "1751899377", "ota_product_name": "双早", "is_hour_room": 0},
        {"ota_room_type_id": "88001", "room_type_name": "180°云际观景双床房「亲子」",
         "ota_product_id": "1754450753", "ota_product_name": "无早", "is_hour_room": 0},
        {"ota_room_type_id": "88001", "room_type_name": "180°云际观景双床房「亲子」",
         "ota_product_id": "1759999999", "ota_product_name": "钟点房套餐", "is_hour_room": 1},
    ],
    "meituan": [
        {"ota_room_type_id": "99001", "room_type_name": "180云际观景双床房",
         "ota_product_id": "2691650969", "ota_product_name": "180云际观景双床房-不含早"},
        {"ota_room_type_id": "99001", "room_type_name": "180云际观景双床房",
         "ota_product_id": "2691659999", "ota_product_name": "180云际观景双床房-4小时-钟点房"},
    ],
}


class QuhuhuOtaMappingTests(unittest.TestCase):
    def test_parse_enabled_channels_excludes_minsu_and_disabled(self):
        payload = {
            "channels": [
                {"channelCode": "Ctrip_Mix_1", "channelName": "携程", "enabled": True},
                {"channelCode": "Meituan_EB2", "channelName": "美团民宿", "enabled": True},
                {"channelCode": "MeituanHotel_EB2", "channelName": "美团酒店", "enabled": True},
                {"channelCode": "Douyin_EB", "channelName": "抖音来客", "enabled": True},
                {"channelCode": "Ctrip_Mix_2", "channelName": "携程", "enabled": False},
            ]
        }
        self.assertEqual(
            mapping.parse_enabled_channels(payload),
            {"meituan": ["MeituanHotel_EB2"], "ctrip": ["Ctrip_Mix_1"]},
        )

    def test_parse_channel_bindings_preserves_all_products(self):
        payload = {
            "pmsRoomTypes": [
                {
                    "pmsRoomTypeCode": "T1001",
                    "pmsRoomTypeName": "大床房",
                    "channelRoomTypes": [
                        {"channelCode": "Ctrip_Mix_1", "channelHotelCode": "123",
                         "channelRoomTypeCode": "11", "channelRoomTypeName": "大床房<无早>"},
                        {"channelCode": "Ctrip_Mix_1", "channelHotelCode": "123",
                         "channelRoomTypeCode": "12", "channelRoomTypeName": "大床房<双早>"},
                    ],
                },
                {
                    "pmsRoomTypeCode": "T1002",
                    "pmsRoomTypeName": "未绑定房型",
                    "channelRoomTypes": [],
                },
            ]
        }
        rows = mapping.parse_channel_bindings(payload, "Ctrip_Mix_1")
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["ota_product_id"] for r in rows], ["11", "12"])

    def test_resolve_via_goods_expands_all_products_under_ota_room_type(self):
        snapshots = {"ctrip": (NOW, CT_BINDINGS), "meituan": (NOW, MT_BINDINGS)}
        rows, master = mapping.resolve_verified_inputs(snapshots, GOODS, NOW.date())
        self.assertEqual(master, {"T25062528799558467": "180°云际观景双床房"})
        plan = build_plan(rows, [], GOODS, master, **mapping.PLAN_OPTIONS)
        self.assertEqual(plan["aliases"], [("T25062528799558467", "180°云际观景双床房", "T25062528799558467")])
        self.assertEqual({b[2]: b[3] for b in plan["bases"]}, {
            "ctrip": "180°云际观景双床房「亲子」",
            "meituan": "180云际观景双床房",
        })
        # All 3 Ctrip products + all 2 Meituan products under the resolved OTA room types are added
        self.assertEqual(len(plan["products"]), 5)
        self.assertFalse(plan["conflicts"])

    def test_missing_ota_goods_skips_auto_mapping_without_guessing_names(self):
        snapshots = {"ctrip": (NOW, CT_BINDINGS), "meituan": (NOW, MT_BINDINGS)}
        rows, _master = mapping.resolve_verified_inputs(snapshots, {"ctrip": [], "meituan": []}, NOW.date())
        self.assertEqual(rows, [])

    def test_conflicting_pms_rooms_on_same_ota_room_type_are_skipped(self):
        conflict_ct = [
            CT_BINDINGS[0],
            {**CT_BINDINGS[1], "pms_room_type_id": "T999", "pms_room_type_name": "另一房型"},
        ]
        rows, master = mapping.resolve_verified_inputs({"ctrip": (NOW, conflict_ct)}, GOODS, NOW.date())
        plan = build_plan(rows, [], GOODS, master, **mapping.PLAN_OPTIONS)
        self.assertFalse(plan["aliases"])
        self.assertFalse(plan["bases"])
        self.assertEqual(plan["conflicts"][0][2], "ambiguous_relation")

    def test_manual_mapping_and_edits_are_strictly_preserved(self):
        snapshots = {"ctrip": (NOW, CT_BINDINGS), "meituan": (NOW, MT_BINDINGS)}
        rows, master = mapping.resolve_verified_inputs(snapshots, GOODS, NOW.date())
        # User manually created MANUAL01 with a different Ctrip room type and left Meituan blank
        existing = [
            {"source_platform": "pms_quhuhu", "source_room_type_name": "180°云际观景双床房",
             "source_product_id": "", "room_type_id": "MANUAL01", "mapping_status": "CONFIRMED",
             "is_active": 1, "remark": ""},
            {"source_platform": "ctrip", "source_room_type_name": "人工指定的携程房型",
             "source_product_id": "", "room_type_id": "MANUAL01", "mapping_status": "CONFIRMED",
             "is_active": 1, "remark": ""},
        ]
        plan = build_plan(rows, existing, GOODS, master, **mapping.PLAN_OPTIONS)
        # Never creates a duplicate T... group or overwrites manual Ctrip choice
        self.assertFalse(plan["aliases"])
        self.assertEqual([b[2] for b in plan["bases"]], ["meituan"])
        self.assertEqual(plan["bases"][0][0], "MANUAL01")
        self.assertTrue(any(c[2] == "manual_ota_mapping" for c in plan["conflicts"]))

    def test_disabled_or_rejected_manual_mapping_is_never_re_added(self):
        snapshots = {"ctrip": (NOW, CT_BINDINGS), "meituan": (NOW, MT_BINDINGS)}
        rows, master = mapping.resolve_verified_inputs(snapshots, GOODS, NOW.date())
        existing = [
            {"source_platform": "pms_quhuhu", "source_room_type_name": "180°云际观景双床房",
             "source_product_id": "", "room_type_id": "MANUAL01", "mapping_status": "CONFIRMED",
             "is_active": 0, "remark": ""},
        ]
        plan = build_plan(rows, existing, GOODS, master, **mapping.PLAN_OPTIONS)
        self.assertFalse(plan["aliases"])
        self.assertFalse(plan["bases"])
        self.assertTrue(all(c[2] == "disabled_pms_alias" for c in plan["conflicts"]))

    def test_manual_multi_alias_merge_is_untouched(self):
        # Mirror real hotel: 云端城市景观大床房 (Meituan) + 云端城市景观大床房A (Ctrip) manually merged into YX07
        snaps = {
            "meituan": (NOW, [{
                "pms_room_type_id": "T1", "pms_room_type_name": "云端城市景观大床房",
                "ota_product_id": "2691650969", "ota_product_name": "美团云端",
            }]),
            "ctrip": (NOW, [{
                "pms_room_type_id": "T2", "pms_room_type_name": "云端城市景观大床房A",
                "ota_product_id": "1751899377", "ota_product_name": "携程云端",
            }]),
        }
        existing = [
            {"source_platform": "pms_quhuhu", "source_room_type_name": "云端城市景观大床房",
             "source_product_id": "", "room_type_id": "YX07", "mapping_status": "CONFIRMED", "is_active": 1, "remark": ""},
            {"source_platform": "pms_quhuhu", "source_room_type_name": "云端城市景观大床房A",
             "source_product_id": "", "room_type_id": "YX07", "mapping_status": "CONFIRMED", "is_active": 1, "remark": ""},
            {"source_platform": "meituan", "source_room_type_name": "180云际观景双床房",
             "source_product_id": "", "room_type_id": "YX07", "mapping_status": "CONFIRMED", "is_active": 1, "remark": ""},
            {"source_platform": "ctrip", "source_room_type_name": "180°云际观景双床房「亲子」",
             "source_product_id": "", "room_type_id": "YX07", "mapping_status": "CONFIRMED", "is_active": 1, "remark": ""},
        ]
        rows, master = mapping.resolve_verified_inputs(snaps, GOODS, NOW.date())
        plan = build_plan(rows, existing, GOODS, master, **mapping.PLAN_OPTIONS)
        self.assertFalse(plan["aliases"])
        self.assertFalse(plan["bases"])
        self.assertFalse(plan["conflicts"])
        # Products under YX07 get filled cleanly without touching manual aliases/bases
        self.assertTrue(all(p[0] == "YX07" for p in plan["products"]))

    def test_room_mappings_page_and_refresh_route_for_quhuhu(self):
        app = Flask(__name__)
        room_mappings.register(app, lambda title, body, key: body)
        settings = {"pms": {"provider": "quhuhu"}, "hotel": {"hotel_id": "yxql"}}
        enriched = {
            "ctrip": (NOW, [{**CT_BINDINGS[0], "ota_room_type_name": "180°云际观景双床房「亲子」"}]),
            "meituan": (NOW, [{**MT_BINDINGS[0], "ota_room_type_name": ""}]),
        }
        with patch.object(room_mappings.runner, "load_settings", return_value=settings), \
             patch.object(view, "load", return_value=enriched), \
             patch.object(room_mappings.store, "list_pms_mapping_rows", return_value=[]), \
             patch.object(room_mappings.store, "room_options", return_value=([], [], [], [])), \
             patch.object(room_mappings.store, "side_room_options", return_value=None):
            resp = app.test_client().get("/room-mappings")
        html = resp.get_data(as_text=True)
        self.assertIn("刷新去呼呼直连映射", html)
        self.assertIn("用于映射", html)
        self.assertIn("待采集 OTA 商品", html)

        with patch.object(room_mappings.runner, "load_settings", return_value=settings), \
             patch.object(view, "refresh", return_value=({"携程": 27, "美团酒店": 9}, {}, {"aliases": 1})):
            post_resp = app.test_client().post("/room-mappings/quhuhu/refresh")
        self.assertEqual(post_resp.status_code, 302)
        self.assertIn("notice=", post_resp.location)

    def test_collection_schema_includes_quhuhu_snapshot_table(self):
        specs = [("quhuhu", Path(mapping.__file__), [])]
        self.assertIn(mapping.TABLE, collection_schema.required_tables("pms_fetch", specs))
        self.assertIn(mapping.TABLE, collection_schema.table_definitions())


if __name__ == "__main__":
    unittest.main()
