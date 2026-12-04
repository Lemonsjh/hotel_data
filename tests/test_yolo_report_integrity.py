import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "yolo_pms"))
import yolo_common
import yolo_room_type_aliases
from yolo_config import Config, YoloError


class YoloReportIntegrityTests(unittest.TestCase):
    def test_aliases_apply_only_to_matching_hotel_and_unclaimed_ids(self):
        path = Mock()
        path.read_text.return_value = json.dumps({
            "_hotel_id": "test-hotel",
            "_生效范围": "房态和 JL11",
            "旧房型": {"pms_room_type_id": "101"},
            "冲突房型": "102",
            "当前房型": "103",
        })
        mapping = {"当前房型": "102"}
        with patch.object(yolo_room_type_aliases, "ALIAS_FILE", path):
            self.assertEqual(yolo_room_type_aliases.apply_room_type_aliases(mapping, "other"), {})
            self.assertEqual(mapping, {"当前房型": "102"})
            self.assertEqual(yolo_room_type_aliases.apply_room_type_aliases(mapping, "test-hotel"), {"旧房型": "101"})
        self.assertEqual(mapping, {"当前房型": "102", "旧房型": "101"})

    def test_incomplete_report_fails_without_a_success_marker(self):
        collect = Mock(return_value={"incomplete": True, "written": 0})
        with (
            patch.object(Config, "from_env", return_value=Config(username="reader")),
            patch.object(yolo_common, "check_reachable", return_value=(True, "")),
            patch.object(sys, "argv", ["report.py"]),
            self.assertRaisesRegex(YoloError, "数据不完整"),
        ):
            yolo_common.report_main("jd02", collect, realtime=True)


if __name__ == "__main__":
    unittest.main()
