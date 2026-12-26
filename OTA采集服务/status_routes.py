from __future__ import annotations

from datetime import datetime

from flask import redirect, render_template, request, url_for

import ota_login_alerts
import runner
import program_update_routes
from price_routes import PRICE_STOP_PATH, price_scheduler_status, start_price_scheduler
from promotion_scheduler import STOP_PATH as PROMOTION_STOP_PATH, scheduler_status as promotion_scheduler_status, start_scheduler as start_promotion_scheduler
from review_reply_routes import REPLY_STOP_PATH, reply_scheduler_status, start_reply_scheduler
from panel_common import (
    manual_scheduler_status,
    page,
    request_manual_scheduler_stop,
    run_background,
    scheduler_view_state,
    start_from_panel,
    start_manual_scheduler,
    status_class,
    status_label,
    task_label,
)


def scheduler_card(key, title, action, icon, info, enabled, executing):
    alive = bool(info.get("alive"))
    state = scheduler_view_state(key, info, enabled)
    busy = state in {"starting", "stopping"}
    labels = {
        "waiting": "定时等待", "running": "已启动", "failed": "启动失败",
        "starting": "正在启动", "unconfirmed": "启动超时，请查看日志",
        "stopped": "未启动", "paused": "已暂停", "stopping": "正在暂停",
        "collecting": "正在采集", "executing": executing,
    }
    color = {"waiting": "good", "running": "good", "failed": "danger", "unconfirmed": "danger", "starting": "warn",
             "collecting": "warn", "executing": "warn", "stopping": "warn"}.get(state, "idle")
    return dict(key=key, title=title, icon=icon, alive=alive, color=color, state=state,
                busy=busy, checked=state == "starting" if busy else alive,
                label=labels.get(state, state), next_run=info.get("next_run_at") if alive and not busy else None,
                action=title + labels[state] if busy else ("暂停" if alive else "开启") + action)


def ota_scope(settings):
    meituan = (settings.get("meituan") or {}).get("enabled", True)
    ctrip = (settings.get("ctrip") or {}).get("enabled", True)
    if meituan and ctrip:
        return "all"
    return "meituan" if meituan else "ctrip" if ctrip else "none"


def task_rows(tasks, settings):
    for name, (platform, _, _) in runner.TASKS.items():
        item = tasks.get(name, {})
        state = item.get("status", "never_run")
        unavailable = runner.task_unavailable_reason(name, platform, settings)
        yield dict(name=name, title=task_label(name), platform=platform, item=item,
                   state=state, label=status_label(state), color=status_class(state),
                   enabled=(settings.get("tasks") or {}).get(name) and not unavailable,
                   unavailable=unavailable)


def register(app) -> None:
    program_update_routes.register(app)
    @app.get("/")
    def index() -> str:
        status = runner.reconcile_stale_run()
        settings = runner.load_settings()
        login_alerts = ota_login_alerts.load_alerts(settings)
        scheduler = manual_scheduler_status()
        price_scheduler = price_scheduler_status()
        reply_scheduler = reply_scheduler_status()
        promotion_scheduler = promotion_scheduler_status()
        tasks = status.get("tasks") or {}
        run_names = status.get("last_run_tasks") or runner.enabled_tasks(settings)
        run_items = [tasks.get(name, {}) for name in run_names]
        success_count = sum(1 for item in run_items if item.get("status") == "success")
        failed_count = sum(1 for item in run_items if item.get("status") in {"failed", "partial_failed"})
        running_count = sum(1 for item in run_items if item.get("status") == "running")
        pending_count = sum(1 for item in run_items if item.get("status") == "pending")
        completed_count = success_count + failed_count
        total = len(run_names)
        current_status = status.get("last_run_status", "never_run")
        is_running = current_status in {"starting", "running", "stopping"}
        schedulers = [
            scheduler_card("collection", "定时采集", "定时采集", "database", scheduler,
                           (settings.get("service") or {}).get("scheduler_enabled", True), "正在采集"),
            scheduler_card("price", "房型调价", "房型调价", "prices", price_scheduler,
                           (settings.get("price_scheduler") or {}).get("enabled", True), "正在调价"),
            scheduler_card("reply", "评论回复", "定时回复", "reply", reply_scheduler,
                           (settings.get("reply_scheduler") or {}).get("enabled", False), "正在回复"),
            scheduler_card("promotion", "推广控制", "推广控制", "promotions", promotion_scheduler,
                           (settings.get("promotion_scheduler") or {}).get("enabled", False), "正在执行"),
        ]
        states = {job["state"] for job in schedulers}
        if "starting" in states:
            refresh_delay = 750
        elif is_running or states & {"running", "collecting", "executing", "stopping"}:
            refresh_delay = 2000
        else:
            refresh_delay = 15000 if "waiting" in states or login_alerts else 0
        metrics = [("success", "成功", success_count), ("failed", "失败", failed_count),
                   ("running", "运行中", running_count), ("pending", "待执行", pending_count)]
        running = next((task_label(name) for name in run_names
                        if tasks.get(name, {}).get("status") == "running"), "")
        today = datetime.now().date()
        body = render_template(
            "status.html", delay=refresh_delay, schedulers=schedulers, scope=ota_scope(settings),
            tasks=list(task_rows(tasks, settings)), warnings=runner.config_warnings(settings),
            alerts=login_alerts, state=status_label(current_status), color=status_class(current_status),
            is_running=is_running, running=running, run_names=run_names, started=status.get("last_run_started_at"),
            metrics=metrics, total=total, completed=completed_count,
            success_count=success_count, failed_count=failed_count, status_label=status_label,
            today=today.strftime("%Y年%m月%d日"), today_iso=today.isoformat(),
        )
        if request.args.get("partial") == "1":
            return body
        return page("酒店数据采集控制台", body + "<script src='/static/status_refresh.js' defer></script>",
                    "status", sidebar=program_update_routes.update_card())

    @app.post("/run/all")
    def run_all():
        run_background(["run-once"])
        return redirect(url_for("index"))

    @app.post("/run/<task>")
    def run_task(task: str):
        if task in runner.TASKS and runner.task_is_available(task, runner.TASKS[task][0], runner.load_settings()):
            run_background(["run-task", task])
        return redirect(url_for("index"))

    @app.post("/run/stop")
    def stop_current_run():
        runner.request_run_stop()
        return redirect(url_for("index"))

    @app.post("/scheduler/collection/start")
    def start_collection_scheduler():
        settings = runner.load_settings()
        settings.setdefault("service", {})["scheduler_enabled"] = True
        runner.save_json(runner.CONFIG_PATH, settings)
        start_from_panel("collection", start_manual_scheduler, settings)
        return redirect(url_for("index"))

    @app.post("/scheduler/collection/stop")
    def stop_collection_scheduler():
        settings = runner.load_settings()
        settings.setdefault("service", {})["scheduler_enabled"] = False
        runner.save_json(runner.CONFIG_PATH, settings)
        request_manual_scheduler_stop()
        return redirect(url_for("index"))

    @app.post("/scheduler/price/start")
    def start_price_scheduler_from_status():
        settings = runner.load_settings()
        settings.setdefault("price_scheduler", {})["enabled"] = True
        runner.save_json(runner.CONFIG_PATH, settings)
        start_from_panel("price", start_price_scheduler, settings)
        return redirect(url_for("index"))

    @app.post("/scheduler/price/stop")
    def stop_price_scheduler_from_status():
        settings = runner.load_settings()
        settings.setdefault("price_scheduler", {})["enabled"] = False
        runner.save_json(runner.CONFIG_PATH, settings)
        PRICE_STOP_PATH.parent.mkdir(parents=True, exist_ok=True)
        PRICE_STOP_PATH.write_text("stop", encoding="utf-8")
        return redirect(url_for("index"))

    @app.post("/scheduler/reply/start")
    def start_reply_scheduler_from_status():
        settings = runner.load_settings()
        settings.setdefault("reply_scheduler", {})["enabled"] = True
        runner.save_json(runner.CONFIG_PATH, settings)
        start_from_panel("reply", start_reply_scheduler, settings)
        return redirect(url_for("index"))

    @app.post("/scheduler/reply/stop")
    def stop_reply_scheduler_from_status():
        settings = runner.load_settings()
        settings.setdefault("reply_scheduler", {})["enabled"] = False
        runner.save_json(runner.CONFIG_PATH, settings)
        REPLY_STOP_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPLY_STOP_PATH.write_text("stop", encoding="utf-8")
        return redirect(url_for("index"))

    @app.post("/scheduler/promotion/start")
    def start_promotion_scheduler_from_status():
        settings = runner.load_settings()
        settings.setdefault("promotion_scheduler", {})["enabled"] = True
        runner.save_json(runner.CONFIG_PATH, settings)
        start_from_panel("promotion", start_promotion_scheduler, settings)
        return redirect(url_for("index"))

    @app.post("/scheduler/promotion/stop")
    def stop_promotion_scheduler_from_status():
        settings = runner.load_settings()
        settings.setdefault("promotion_scheduler", {})["enabled"] = False
        runner.save_json(runner.CONFIG_PATH, settings)
        PROMOTION_STOP_PATH.parent.mkdir(parents=True, exist_ok=True)
        PROMOTION_STOP_PATH.write_text("stop", encoding="utf-8")
        return redirect(url_for("index"))
