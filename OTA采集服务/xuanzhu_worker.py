"""一轮选住采集顺序运行各报表。失败或超时后，下一项使用全新进程。"""
import importlib
import json
from pathlib import Path
import subprocess
import sys
import time

from process_runner import read_result, start_process, stop_process_tree

DONE = "__XUANZHU_RESULT__ "


def serve():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from xuanzhu_pms.sessions import session_scope

    with session_scope():
        for line in sys.stdin:
            module, args = json.loads(line)
            try:
                report = importlib.import_module("xuanzhu_pms." + module)
                code = report.main(args)
            except (Exception, SystemExit) as exc:
                print(f"选住 {module} 执行异常（{type(exc).__name__}）")
                code = 1
            print(DONE + str(code), flush=True)


class ReportWorker:
    process = None

    def close(self):
        process, self.process = self.process, None
        if process is not None:
            try:
                process.stdin.close()
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                stop_process_tree(process)

    def run(self, command, *, cwd, env, **options):
        from update_guard import ensure_not_updating
        ensure_not_updating()
        python, script, *args = command
        result = None
        try:
            if self.process is None or self.process.poll() is not None:
                self.close()
                self.process, self.output, self.reader = start_process(
                    [python, "-u", str(Path(__file__).resolve())], cwd, env, interactive=True)
            started = time.monotonic()
            module = Path(script).stem
            print(json.dumps([module, args]), file=self.process.stdin, flush=True)
            result = read_result(self.process, self.output, self.reader, marker=DONE, **options)
            # 耗时只写日志，避免成为状态页提取的最后一行错误。
            with options["log_path"].open("a", encoding="utf-8") as log:
                log.write(f"选住 {module} 耗时 {time.monotonic() - started:.2f} 秒\n")
            return result
        finally:
            if not result or result.return_code or any(s.startswith("SKIP [") for s in result.output_tail.splitlines()):
                self.close()


if __name__ == "__main__":
    serve()
