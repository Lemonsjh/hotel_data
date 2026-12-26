from __future__ import annotations

from datetime import datetime
from pathlib import Path

from flask import request, url_for

import runner
from panel_common import esc, page, task_label


def _log_meta(filename: str) -> tuple[str, str]:
    lower = filename.lower()
    for task_name, (platform, _, _) in sorted(runner.TASKS.items(), key=lambda kv: -len(kv[0])):
        if task_name in lower:
            return platform, task_label(task_name)
    if "meituan" in lower:
        return "meituan", ""
    if "ctrip" in lower:
        return "ctrip", ""
    if any(key in lower for key in ("pms", "foxhis", "bdx", "huiyun", "rezen", "xuanzhu", "yolo", "zhuzher", "quhuhu")):
        return "pms", ""
    return "other", ""


def register(app) -> None:
    @app.get("/logs")
    def logs() -> str:
        rows = []
        counts = {"": 0, "meituan": 0, "ctrip": 0, "pms": 0, "other": 0}
        for path in sorted(runner.LOG_DIR.glob("*.log"), reverse=True)[:50]:
            info = path.stat()
            size = info.st_size
            label = f"{size} B" if size < 1024 else f"{size / 1024:.1f} KB"
            modified = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            link = esc(url_for("log_detail", path=str(path)))
            platform, friendly = _log_meta(path.name)
            counts[""] += 1
            counts[platform] = counts.get(platform, 0) + 1
            badge = f"<span class='log-tag log-tag-{esc(platform)}'>{esc(friendly)}</span>" if friendly else ""
            search_text = f"{path.name} {friendly}".strip()
            rows.append(
                f"<tr data-row='{esc(search_text)}' data-platform='{esc(platform)}'>"
                f"<td><a href='{link}'>{esc(path.name)}</a>{badge}</td>"
                f"<td>{modified}</td><td title='{size} bytes'>{label}</td>"
                f"<td><a href='{link}'>查看日志</a></td></tr>"
            )
        tab_items = [("", "全部"), ("meituan", "美团"), ("ctrip", "携程"), ("pms", "PMS")]
        if counts.get("other"):
            tab_items.append(("other", "其他"))
        tabs = "".join(
            f"<button type='button' data-platform-filter='{key}' aria-pressed='{'false' if key else 'true'}'>"
            f"{text}<small>{counts.get(key, 0)}</small></button>"
            for key, text in tab_items
        )
        empty = "没有匹配的日志文件。" if rows else "暂无运行日志。"
        body = f"""
        <section class="panel" data-list="logs">
          <div class="panel-heading log-panel-head">
            <h2>日志文件 <small>显示 {len(rows)} 个，最多 50 个</small></h2>
            <div class="filter-tabs" role="group" aria-label="按平台筛选日志">{tabs}</div>
          </div>
          <div class="table-wrap"><table>
            <tr><th>文件名</th><th>修改时间</th><th>文件大小</th><th>操作</th></tr>
            {''.join(rows)}
          </table></div>
          <p class="empty" data-empty{' hidden' if rows else ''}>{empty}</p>
        </section>
        """
        return page("运行日志", body, "logs")

    @app.get("/log")
    def log_detail() -> str:
        path = Path(request.args.get("path", ""))
        if not path.exists() or runner.LOG_DIR not in path.resolve().parents:
            return page("运行日志", "<section class='panel'><p>日志不存在。</p></section>", "logs")
        content = path.read_text(encoding="utf-8", errors="replace")[-20000:]
        body = (
            "<section class='panel'>"
            "<div class='panel-heading log-detail-head'>"
            "<h2>日志内容 <small>显示末尾 20,000 个字符以内</small></h2>"
            "<button type='button' class='secondary compact' data-copy-log>复制日志</button>"
            "</div>"
            f"<pre id='log-content'>{esc(content)}</pre></section>"
        )
        return page(path.name, body, "logs")
