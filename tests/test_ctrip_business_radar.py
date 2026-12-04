import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "携程OTA数据采集代码"))
import ctrip_business_radar_data as radar


def payload():
    return {
        "resStatus": {"rcode": 200},
        "overview": {
            "factors": [
                {"factorCode": "operation", "score": 2.8},
                {"factorCode": "quality", "score": 4.2},
                {"factorCode": "information", "score": 5.0},
                {"factorCode": "service_fee", "score": 4.7},
                {"factorCode": "attractiveness", "score": 5.0},
            ],
            "realtimeCityRanking": {"text": "B级"},
            "cityStarRankDetail": {"rankText": "B+级"},
            "zoneRankDetail": {"rankText": "C级"},
            "competitorRanking": {"text": "C级"},
        },
    }


class CtripBusinessRadarTests(unittest.TestCase):
    captured_at = datetime(2026, 12, 4, 11, 20)

    def test_radar_scores_and_grades_use_their_own_columns(self):
        row = dict(zip(radar.HEADERS, radar.build_row(payload(), "test-hotel", self.captured_at), strict=True))
        self.assertEqual(row, {
            "hotel_id": "test-hotel", "hotel_name": radar.DEFAULT_HOTEL_NAME, "platform_scope": "ctrip",
            "business_date": self.captured_at.date(), "snapshot_time": self.captured_at,
            "information_score": 5.0, "attractiveness_score": 5.0, "quality_score": 4.2,
            "operation_score": 2.8, "service_fee_score": 4.7, "city_grade": "B级",
            "city_star_grade": "B+级", "business_zone_grade": "C级", "competitor_grade": "C级",
        })

    def test_zero_score_and_unavailable_grade_are_valid(self):
        response = payload()
        response["overview"]["factors"][0]["score"] = 0
        response["overview"].pop("competitorRanking")
        row = dict(zip(radar.HEADERS, radar.build_row(response, "test-hotel", self.captured_at), strict=True))
        self.assertEqual(row["operation_score"], 0)
        self.assertIsNone(row["competitor_grade"])

    def test_missing_score_never_calls_the_writer(self):
        response = payload()
        response["overview"]["factors"][0].pop("score")
        with (
            patch.dict(os.environ, {"HOTEL_ID": "test-hotel"}),
            patch.object(radar, "FlowBrowserClient") as browser,
            patch.object(radar, "sync_metric_history_table") as writer,
        ):
            browser.return_value.__enter__.return_value.post_json.return_value = response
            with self.assertRaisesRegex(RuntimeError, "五项得分不完整"):
                radar.main()
            writer.assert_not_called()
