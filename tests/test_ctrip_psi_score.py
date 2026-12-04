import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "携程OTA数据采集代码"))
import ctrip_psi_score_data as psi


NO_SCORE = {
    "psiScoreBo": None, "yestPsiScoreBo": None, "detailBo": None, "showLackingDataTipSwitch": "T",
}


class CtripPsiScoreTests(unittest.TestCase):
    def test_confirmed_empty_score_finishes_without_replacing_data(self):
        with (
            patch.object(psi, "FlowBrowserClient") as browser,
            patch.object(psi, "sync_metric_history_table") as sync_summary,
            patch.object(psi, "sync_table") as sync_metrics,
        ):
            browser.return_value.__enter__.return_value.post_json.return_value = {"code": 0, "data": NO_SCORE}
            self.assertEqual(psi.main(), 0)
        sync_summary.assert_not_called()
        sync_metrics.assert_not_called()

    def test_unconfirmed_empty_and_error_responses_still_fail(self):
        captured_at = datetime(2026, 12, 4)
        for response in (
            {"code": 0, "data": None},
            {"code": 0, "data": {"showLackingDataTipSwitch": "T"}},
            {"code": 0, "data": {**NO_SCORE, "showLackingDataTipSwitch": "F"}},
            {"code": 500, "data": NO_SCORE},
        ):
            with self.subTest(response=response), self.assertRaises(RuntimeError):
                psi.build_rows(response, captured_at)

    def test_valid_score_is_collected_even_when_hint_is_enabled(self):
        response = {"code": 0, "data": {
            **NO_SCORE,
            "psiScoreBo": {"totalScore": 90, "basicScoreExtList": [{"id": 1, "score": 8}]},
            "detailBo": {"historicalQuantity": 50},
        }}
        with patch.dict(os.environ, {"HOTEL_ID": "test-hotel"}):
            summary, metrics = psi.build_rows(response, datetime(2026, 12, 4))
        self.assertEqual(summary[psi.SUMMARY_HEADERS.index("psi_total_score")], 90)
        self.assertEqual(metrics[0][psi.METRIC_HEADERS.index("metric_value")], 50)
