import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "OTA采集服务"))
from process_runner import ProcessCancelledError, ProcessTimeoutError, run_streamed


class StreamTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.log = Path(directory.name) / "process.log"

    def execute(self, code, timeout=10, **options):
        return run_streamed(
            [sys.executable, "-u", "-c", code], cwd=str(ROOT), env=os.environ.copy(),
            log_path=self.log, timeout=timeout, transform=lambda line: line.replace("private", "***"),
            **options,
        )

    def test_script_logs_full_output_and_returns_last_500_lines(self):
        result = self.execute("for i in range(501): print('private', i)")
        self.assertEqual(result.return_code, 0)
        self.assertEqual(result.output_tail.splitlines(), [f"*** {i}" for i in range(1, 501)])
        failed = self.execute("import sys; print('private', file=sys.stderr); sys.exit(7)", append=True)
        self.assertEqual(failed.return_code, 7)
        self.assertEqual(self.log.read_text("utf8"), "*** 0\n" + result.output_tail + "***\n")

    def test_script_timeout_and_cancellation_are_distinct(self):
        script = "import time; time.sleep(15)"
        with self.assertRaises(ProcessTimeoutError):
            self.execute(script, timeout=0)
        with self.assertRaises(ProcessCancelledError):
            self.execute(script, should_cancel=lambda: True)
        self.assertIn("interrupted by user", self.log.read_text("utf8"))
