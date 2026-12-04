import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "携程OTA数据采集代码"))
import ctrip_review_channels as review


class CtripReviewChannelsTests(unittest.TestCase):
    def test_collects_overview_and_rankings_without_tongcheng(self):
        counts = {
            "ctripCount": {"commentCount": 1},
            "qunarCount": {"commentCount": 2},
            "zxCount": {"commentCount": 3},
        }
        rating = {"ratingInfo": {"ratingAll": 4.5}}
        session = Mock()
        with patch.object(review, "review_session", return_value=session), patch.object(
            review, "post_json", side_effect=[counts, rating, rating, rating]
        ) as post:
            channels = review.collect_review_channels()

        self.assertEqual(
            [(url, payload.get("channelSource", payload.get("channelSources")))
             for _, url, payload in (call.args for call in post.call_args_list)],
            [(review.COUNT_URL, ["trip", "qunar", "zx"]),
             (review.RATING_URL, "trip"), (review.RATING_URL, "qunar"), (review.RATING_URL, "zx")],
        )
        self.assertEqual(
            [(label, values["total_review_count"]) for label, _, values in channels],
            [("携程", 1), ("去哪儿", 2), ("智行", 3)],
        )
        session.close.assert_called_once_with()
