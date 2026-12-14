from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "OTA采集服务"))
from process_runner import ProcessCancelledError, ProcessTimeoutError
from xuanzhu_worker import ReportWorker
from xuanzhu_pms.common import SOURCE, run
from xuanzhu_pms.sessions import reusable, session_scope


class SessionTests(unittest.TestCase):
    def test_initial_and_recent_preview_do_not_connect_to_mysql(self):
        now = datetime(2026, 12, 13, 4)
        with patch("xuanzhu_pms.common.settings", return_value=("hotel", "code", "session")), \
                patch("ota_mysql_writer.connect_mysql") as connect:
            for report in ("jy01", "jy03", "rs01"):
                history, execute = Mock(), Mock(return_value="")
                self.assertEqual(run(report, [], lambda: now, execute, history), 0)
                execute.assert_not_called()
                flag = "--dry-run-latest" if report == "jy03" else "--dry-run-yesterday"
                for arg in ("--dry-run", flag):
                    self.assertEqual(run(report, [arg], lambda: now, execute, history), 0)
                    execute.assert_called_with("hotel", "code", "session", now, True, initialized=arg == flag)
                history.assert_not_called()
            connect.assert_not_called()

    def test_update_window_depends_on_selected_platform_history(self):
        now = datetime(2026, 12, 13, 5)
        with patch("xuanzhu_pms.common.settings", return_value=("hotel", "code", "session")), \
                patch("ota_mysql_writer.connect_mysql") as connect:
            for exists in (False, True):
                history, execute = Mock(return_value=exists), Mock(return_value="")
                self.assertEqual(run("rs01", [], lambda: now, execute, history), 0)
                history.assert_called_once_with(connect.return_value.__enter__.return_value, "hotel", source=SOURCE)
                execute.assert_called_once_with("hotel", "code", "session", now, False, initialized=exists)

    def test_reuse_is_limited_to_one_round_and_hotel(self):
        closed = []

        @reusable
        @contextmanager
        def open_session(cookie, hotel):
            try:
                yield object()
            finally:
                closed.append(hotel)

        with session_scope():
            with open_session("a", "1") as first, open_session("a", "1") as again:
                self.assertIs(first, again)
            with open_session("a", "2") as other:
                self.assertIsNot(first, other)
            self.assertFalse(closed)
        self.assertEqual(closed, ["2", "1"])
        with open_session("a", "1") as new:
            self.assertIsNot(first, new)
        self.assertEqual(len(closed), 3)

    def test_worker_restarts_after_timeout_or_report_failure(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as root:
            worker = ReportWorker()
            try:
                def run(timeout=15, cancel=False):
                    return worker.run([sys.executable, "xuanzhu_room_status.py", "--dry-run"],
                                      env={**os.environ, "XUANZHU_COOKIE": "", "PYTHONIOENCODING": "utf-8"},
                                      cwd=root, timeout=timeout, log_path=Path(root)/"test.log", append=True,
                                      transform=lambda line: line, should_cancel=lambda: cancel)

                with self.assertRaises(ProcessTimeoutError):
                    run(timeout=0)
                self.assertIsNone(worker.process)
                with self.assertRaises(ProcessCancelledError):
                    run(cancel=True)
                self.assertIsNone(worker.process)
                failure = run()
                self.assertEqual(failure.return_code, 1)
                self.assertIn("请配置酒店", failure.output_tail)
                self.assertNotIn("耗时", failure.output_tail)
                self.assertIn("选住 xuanzhu_room_status 耗时", (Path(root) / "test.log").read_text("utf-8"))
                self.assertIsNone(worker.process)
            finally:
                worker.close()
