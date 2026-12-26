from __future__ import annotations

from datetime import datetime
from pathlib import Path

from flask import request, url_for

import runner
from panel_common import esc, page


def register(app) -> None:
    @app.get("/logs")
    def logs() -> str:
        rows = []
        for path in sorted(runner.LOG_DIR.glob("*.log"), reverse=True)[:50]:
            info = path.stat()
            size = info.st_size
            label = f"{size} B" if size < 1024 else f"{size / 1024:.1f} KB"
            modified = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            link = esc(url_for("log_detail", path=str(path)))
            rows.append(
                f"<tr data-row='{esc(path.name)}'><td><a href='{link}'>{esc(path.name)}</a></td>"
                f"<td>{modified}</td><td title='{size} bytes'>{label}</td>"
                f"<td><a href='{link}'>查看日志</a></td></tr>"
            )
        empty = "没有匹配的日志文件。" if rows else "暂无运行日志。"
        body = f"""
        <section class="panel" data-list="logs">
          <h2>日志文件 <small>显示 {len(rows)} 个，最多 50 个</small></h2>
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
        return page(path.name, f"<section class='panel'><h2>日志内容 <small>显示末尾 20,000 个字符以内</small></h2><pre>{esc(content)}</pre></section>", "logs")
