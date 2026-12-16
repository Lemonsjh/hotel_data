import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "美团OTA数据采集代码"))
import meituan_pending_reviews as pending
import meituan_review_reply_task as reply


def page(index, ids, count=12):
    return {"data": {"offset": index, "limit": 10, "total": 2000, "mtUnRepliedNum": count,
                     "dpUnRepliedNum": 0, "commentList": [{"id": i} for i in ids]}}


class MeituanPendingTests(unittest.TestCase):
    def test_reply_batch_checks_pending_once_and_uses_submit_result(self):
        tasks = [dict(id=i, review_id=str(i), reply_content="谢谢", channel_source="meituan")
                 for i in range(1, 5)]
        with ExitStack() as stack:
            def mock(name, **kwargs):
                return stack.enter_context(patch.object(reply, name, **kwargs))
            mock("POI_ID", new="1")
            mock("BIZ_ACCOUNT_ID", new="2")
            mock("fail_interrupted_tasks")
            mock("claim_tasks", return_value=tasks)
            mock("review_reply_state", side_effect=[False, False, True, False])
            client = mock("ReplyClient").return_value
            pending_list = mock("collect_channel", return_value=[("1",), ("2",)])
            complete = mock("complete_task")
            failed = mock("fail_task")
            self.assertEqual(reply.run("hotel", 10, None), 1)
            pending_list.assert_called_once()
            self.assertEqual([c.args[0] for c in client.reply.call_args_list], ["1", "2"])
            client.platform_reply_state.assert_not_called()
            self.assertEqual([c.kwargs["newly_replied"] for c in complete.call_args_list], [True, True, False])
            self.assertEqual(failed.call_args.args[0], 4)

    def test_reply_requires_http_and_business_success(self):
        client = reply.ReplyClient.__new__(reply.ReplyClient)
        client.page = Mock()
        with patch.object(reply, "BIZ_ACCOUNT_ID", "2"):
            for status, code in [(200, 0), (200, 10000), (200, None), (200, False), (200, 500), (503, 0)]:
                with self.subTest(status=status, code=code):
                    client.page.evaluate.return_value = {"status": status, "body": {"code": code}}
                    if status == 200 and type(code) is int and code in (0, 10000):
                        client.reply("1", "谢谢", 1)
                    else:
                        with self.assertRaises(RuntimeError):
                            client.reply("1", "谢谢", 1)

    def test_paginate_by_pending_count_and_clear_empty_dianping(self):
        client = Mock()
        client.fetch_page.side_effect = [page(1, range(1, 11)), page(2, [11, 12]), page(1, [])]
        with patch.object(pending.time, "sleep"):
            rows = pending.collect_channel(client, "美团", "meituan")
        self.assertEqual([r[0] for r in rows], [str(i) for i in range(1, 13)])
        client.fetch_page.assert_called_with(2, 10, reply_type=3)
        self.assertEqual(pending.collect_channel(client, "大众点评", "dianping"), [])

    def test_reject_partial_duplicate_or_changed_count(self):
        for second in [page(2, [11]), page(2, [10, 11]), page(2, [11, 12], 13)]:
            client = Mock()
            client.fetch_page.side_effect = [page(1, range(1, 11)), second]
            with patch.object(pending.time, "sleep"), self.assertRaises(ValueError):
                pending.collect_channel(client, "美团", "meituan")

    def test_confirmed_reply_removes_only_matching_snapshot(self):
        db = MagicMock()
        db.__enter__.return_value = db
        cursor = db.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (1,)
        task = dict(channel_source="dianping", id=1, review_id="2", reply_content="谢谢")
        with patch.object(reply, "connect_mysql", return_value=db), patch.object(reply, "POI_ID", "3"):
            reply.complete_task("hotel", task, newly_replied=True)
        deletes = [args[1] for args, _ in cursor.execute.call_args_list if args[0].startswith("DELETE")]
        self.assertEqual(deletes, [("hotel", "dianping", "2", "3")])
        db.commit.assert_called_once()

    def test_browser_lock_busy_releases_claimed_tasks_back_to_pending(self):
        tasks = [dict(id=10, review_id="100", reply_content="谢谢", channel_source="meituan"),
                 dict(id=11, review_id="101", reply_content="感谢", channel_source="dianping")]
        with ExitStack() as stack:
            def mock(name, **kwargs):
                return stack.enter_context(patch.object(reply, name, **kwargs))
            mock("POI_ID", new="1")
            mock("BIZ_ACCOUNT_ID", new="2")
            mock("fail_interrupted_tasks")
            mock("claim_tasks", return_value=tasks)
            mock("ReplyClient", side_effect=RuntimeError("Meituan browser profile is busy; retry after the active task finishes"))
            release = mock("release_claimed_tasks")
            failed = mock("fail_task")
            self.assertEqual(reply.run("hotel", 10, None), 1)
            release.assert_called_once_with([10, 11])
            failed.assert_not_called()

    def test_client_init_error_records_actual_failure_instead_of_leaving_processing(self):
        tasks = [dict(id=20, review_id="200", reply_content="谢谢", channel_source="meituan")]
        with ExitStack() as stack:
            def mock(name, **kwargs):
                return stack.enter_context(patch.object(reply, name, **kwargs))
            mock("POI_ID", new="1")
            mock("BIZ_ACCOUNT_ID", new="2")
            mock("fail_interrupted_tasks")
            mock("claim_tasks", return_value=tasks)
            mock("ReplyClient", side_effect=RuntimeError("Timeout 45000ms exceeded"))
            release = mock("release_claimed_tasks")
            failed = mock("fail_task")
            self.assertEqual(reply.run("hotel", 10, None), 1)
            release.assert_not_called()
            failed.assert_called_once_with(20, "初始化美团评价页：Timeout 45000ms exceeded")

    def test_release_claimed_tasks_only_resets_processing_rows(self):
        db = MagicMock()
        db.__enter__.return_value = db
        cursor = db.cursor.return_value.__enter__.return_value
        with patch.object(reply, "connect_mysql", return_value=db):
            reply.release_claimed_tasks([10, 11])
        sql, params = cursor.execute.call_args.args
        self.assertIn("SET status='pending', error_message=NULL", sql)
        self.assertIn("WHERE id IN (%s, %s) AND status='processing'", sql)
        self.assertEqual(params, (10, 11))
