from __future__ import annotations

import queue
import os
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class ProcessResult:
    return_code: int
    output_tail: str


class ProcessTimeoutError(TimeoutError):
    def __init__(self, timeout: int, output_tail: str):
        super().__init__(f"timeout after {timeout}s")
        self.timeout = timeout
        self.output_tail = output_tail


class ProcessCancelledError(RuntimeError):
    def __init__(self, output_tail: str):
        super().__init__("process interrupted by user")
        self.output_tail = output_tail


def stop_process_tree(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    else:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def run_streamed(command: list[str], *, cwd: str, env: dict[str, str], **options) -> ProcessResult:
    from update_guard import ensure_not_updating
    ensure_not_updating()
    return read_result(*start_process(command, cwd, env), **options)


def start_process(command, cwd, env, *, interactive=False):
    process = subprocess.Popen(
        command, cwd=cwd, env=env, stdin=subprocess.PIPE if interactive else None,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    output_queue: queue.Queue[str | None] = queue.Queue()

    def read_output() -> None:
        try:
            with process.stdout:
                for line in process.stdout:
                    output_queue.put(line)
        finally:
            output_queue.put(None)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    return process, output_queue, reader


def read_result(process, output_queue, reader, *, timeout: int, log_path: Path,
                transform: Callable[[str], str], append=False, should_cancel=None, marker=None) -> ProcessResult:
    """普通脚本读到退出，常驻进程只读到当前报表的结束标记。"""
    deadline = time.monotonic() + timeout
    tail: deque[str] = deque(maxlen=None if marker else 500)
    stream_closed = False

    with log_path.open("a" if append else "w", encoding="utf-8") as log:
        while not stream_closed or process.poll() is None:
            cancelled = process.poll() is None and should_cancel and should_cancel()
            remaining = deadline - time.monotonic()
            if cancelled or remaining <= 0:
                stop_process_tree(process)
                reader.join(timeout=2)
                while not output_queue.empty():
                    item = output_queue.get_nowait()
                    if item is not None:
                        tail.append(transform(item))
                        log.write(tail[-1])
                if cancelled:
                    log.write("\n[interrupted by user]\n")
                    raise ProcessCancelledError("".join(tail))
                raise ProcessTimeoutError(timeout, "".join(tail))
            try:
                item = output_queue.get(timeout=min(0.25, remaining))
            except queue.Empty:
                continue
            if item is None:
                if marker:
                    raise RuntimeError("报表进程提前退出")
                stream_closed = True
                continue
            if marker and item.startswith(marker):
                return ProcessResult(int(item[len(marker):]), "".join(tail))
            clean = transform(item)
            log.write(clean)
            log.flush()
            tail.append(clean)

    return ProcessResult(process.wait(), "".join(tail))
