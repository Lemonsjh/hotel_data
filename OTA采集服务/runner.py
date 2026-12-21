from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from process_runner import ProcessCancelledError, ProcessTimeoutError, run_streamed
from settings_validation import require_valid_settings
from data_retention import DEFAULT_RETENTION, retention_settings
from collection_schema import ensure_task_tables
import pms_providers
import config_transaction


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
CONFIG_PATH = ROOT / "config" / "settings.json"
STATUS_PATH = ROOT / "state" / "status.json"
LOG_DIR = ROOT / "logs"
RUN_STOP_PATH = ROOT / "state" / "collection_run.stop"
BYPMS_DEFAULTS = {
    "enabled": False,
    "hotel_name": "",
    "cookie": "",
    "code_dir": "宝寓PMS数据采集代码",
    "state_url": "https://www.bypms.cn/console/state/get",
    "room_master_url": "",
    "channel_mapping_url": "https://pms-api.bypms.cn/channel/api/v1/channel-unit/list",
    "daily_report_url": "https://pms-api.bypms.cn/report/api/v1/daily-report/list",
    "monthly_report_url": "https://pms-api.bypms.cn/report/api/v1/normal-report/list",
    "contract_url": "https://pms-api.bypms.cn/core/api/v1/contract/get",
    "classification_url": "https://www.bypms.cn/console/report/get",
    "payment_url": "https://www.bypms.cn/console/finance/payment/get",
    "timeout_seconds": 120,
}


TASKS = {
    "meituan_business": ("meituan", "bussiness_data.py", []),
    "meituan_flow_conversion": ("meituan", "meituan_flow_conversion_data.py", []),
    "meituan_joined_rights": ("meituan", "meituan_joined_rights_data.py", []),
    "meituan_promotion_status": ("meituan", "meituan_promotion_status_data.py", []),
    "meituan_video_upload_status": ("meituan", "meituan_video_upload_status_data.py", []),
    "meituan_promotion_performance": ("meituan", "meituan_promotion_performance_data.py", []),
    "meituan_promotion_balance": ("meituan", "meituan_promotion_balance_data.py", []),
    "meituan_order_loss": ("meituan", "meituan_order_loss_data.py", []),
    "meituan_scan_order": ("meituan", "meituan_scan_order_data.py", []),
    "meituan_order_detail": ("meituan", "meituan_order_detail_data.py", []),
    "meituan_user_source": ("meituan", "meituan_user_source_data.py", []),
    "meituan_review": ("meituan", "meituan_review_data.py", []),
    "meituan_review_detail": ("meituan", "meituan_review_detail_data.py", []),
    "meituan_promotion": ("meituan", "meituan_promotion_data.py", []),
    "meituan_goods_price": ("meituan", "meituan_goods_price_mapping.py", []),
    "meituan_nearby_event": ("meituan", "meituan_nearby_event_data.py", []),
    "ctrip_business": ("ctrip", "ctrip_business_data.py", []),
    "ctrip_competition_metrics_30d": ("ctrip", "ctrip_competition_metrics_30d_data.py", []),
    "ctrip_flow_conversion": ("ctrip", "ctrip_flow_conversion_data.py", []),
    "ctrip_order_detail": ("ctrip", "ctrip_order_detail_data.py", []),
    "ctrip_order_loss": ("ctrip", "ctrip_order_loss_data.py", []),
    "ctrip_joined_rights": ("ctrip", "ctrip_joined_rights_data.py", []),
    "ctrip_promotion_status": ("ctrip", "ctrip_promotion_status_data.py", []),
    "ctrip_video_upload_status": ("ctrip", "ctrip_video_upload_status_data.py", []),
    "ctrip_user_profile": ("ctrip", "ctrip_user_profile_data.py", []),
    "ctrip_psi_score": ("ctrip", "ctrip_business_radar_data.py", []),
    "ctrip_promotion_performance": ("ctrip", "ctrip_promotion_performance_data.py", []),
    "ctrip_promotion_balance": ("ctrip", "ctrip_promotion_balance_data.py", []),
    "ctrip_review": ("ctrip", "ctrip_review_data.py", ["--sync-db"]),
    "ctrip_review_detail": ("ctrip", "ctrip_review_detail_data.py", ["--sync-db"]),
    "meituan_pending_reviews": ("meituan", "meituan_pending_reviews.py", []),
    "ctrip_pending_reviews": ("ctrip", "ctrip_pending_reviews.py", []),
    "ctrip_promotion": ("ctrip", "ctrip_promotion_data.py", ["--sync-db"]),
    "ctrip_goods_price": ("ctrip", "ctrip_goods_price_mapping.py", []),
    "pms_fetch": ("pms", "fetch_main.py", []),
}


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_json(path: Path, data: Any) -> None:
    if path == CONFIG_PATH:
        with config_transaction.transaction(path):
            config_transaction.check_writable(path)
            _save_json(path, data)
        return
    _save_json(path, data)


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=2)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as file:
        file.write(content)
        temporary = Path(file.name)
    try:
        for attempt in range(4):
            try:
                os.replace(temporary, path)
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) not in {5, 32, 33} or attempt == 3:
                    raise
                time.sleep(0.05 * 2 ** attempt)
    finally:
        temporary.unlink(missing_ok=True)


def load_settings() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"Missing config: {CONFIG_PATH}")
    settings = require_valid_settings(load_json(CONFIG_PATH, {}), CONFIG_PATH)
    tasks = settings.setdefault("tasks", {})
    changed = False
    if "meituan_exposure_source" in tasks:
        tasks.pop("meituan_exposure_source")
        changed = True
    for name in TASKS:
        if name not in tasks:
            tasks[name] = (bool(tasks.get(name.replace("_pending_reviews", "_review_detail")))
                           if name in {"meituan_pending_reviews", "ctrip_pending_reviews"}
                           else name in {"meituan_promotion_balance", "ctrip_promotion_balance"})
            changed = True
    pms = settings.setdefault("pms", {})
    selected, provider_changed = pms_providers.normalize_provider(settings)
    changed = changed or provider_changed
    pms["provider"] = selected
    bypms = settings.setdefault("bypms", {})
    for name, value in BYPMS_DEFAULTS.items():
        if name not in bypms:
            bypms[name] = value
            changed = True
    for key, defaults in (("foxhis", pms_providers.FOXHIS_DEFAULTS),
                          ("huiyun", pms_providers.HUIYUN_DEFAULTS),
                          ("bdx", pms_providers.BDX_DEFAULTS),
                          ("quhuhu", pms_providers.QUHUHU_DEFAULTS),
                          ("xuanzhu", pms_providers.XUANZHU_DEFAULTS),
                          ("zhuzher", pms_providers.ZHUZHER_DEFAULTS),
                          ("yolo", pms_providers.YOLO_DEFAULTS),
                          ("rezen", pms_providers.REZEN_DEFAULTS),
                          ("meituan_rezen", pms_providers.DUAL_DEFAULTS)):
        section = settings.setdefault(key, {})
        for name, value in defaults.items():
            if name not in section:
                section[name] = value
                changed = True
    if pms_providers.enforce_exclusive_enable(settings, selected):
        changed = True
    legacy_bypms_tasks = ("bypms_room_status", "bypms_channel_mapping")
    if selected == "bypms" and any(tasks.get(name) for name in legacy_bypms_tasks):
        if not tasks.get("pms_fetch"):
            tasks["pms_fetch"] = True
            changed = True
    for name in legacy_bypms_tasks:
        if name in tasks:
            tasks.pop(name)
            changed = True
    retention = settings.setdefault("data_retention", {})
    for name, value in DEFAULT_RETENTION.items():
        if name not in retention:
            retention[name] = value
            changed = True
    if changed:
        save_json(CONFIG_PATH, settings)
    return settings


def backfill_pms_hotel_name(hotel_name: Any) -> bool:
    """Save an automatically identified PMS hotel name only when configuration is blank."""
    name = str(hotel_name or "").strip()
    if not name:
        return False
    settings = load_settings()
    pms = settings.setdefault("pms", {})
    if str(pms.get("hotel_name") or "").strip():
        return False
    pms["hotel_name"] = name
    save_json(CONFIG_PATH, settings)
    return True


def backfill_bypms_hotel_name(hotel_name: Any) -> bool:
    """Save the ByPMS API hotel name only when the configuration is blank."""
    name = str(hotel_name or "").strip()
    if not name:
        return False
    settings = load_settings()
    bypms = settings.setdefault("bypms", {})
    if str(bypms.get("hotel_name") or "").strip():
        return False
    bypms["hotel_name"] = name
    save_json(CONFIG_PATH, settings)
    return True


def backfill_bypms_hotel_name_from_summary(settings: dict[str, Any]) -> bool:
    summary_path = output_path(settings) / "bypms_daily_report_summary.json"
    try:
        summary = load_json(summary_path, {})
    except (OSError, ValueError):
        return False
    return backfill_bypms_hotel_name(summary.get("hotel_name"))


def ensure_foxhis_hotel_name(settings: dict[str, Any]) -> None:
    foxhis = settings.setdefault("foxhis", {})
    if str(foxhis.get("hotel_name") or "").strip():
        return
    if len(configured_foxhis_accounts(foxhis)) >= 2:
        raise RuntimeError("汇总酒店名称为空，多个业务库本轮不采集。")
    code_dir = str(project_path(foxhis.get("code_dir"), pms_providers.FOXHIS_DEFAULTS["code_dir"]))
    if code_dir not in sys.path:
        sys.path.insert(0, code_dir)
    from foxhis_common import Config, resolve_hotel_name
    name = resolve_hotel_name(Config.from_env(build_env(settings, "foxhis")))
    latest = load_settings()
    latest_foxhis = latest.setdefault("foxhis", {})
    if (active_pms_provider(latest) != "foxhis" or internal_hotel_id(latest) != internal_hotel_id(settings)
            or any(latest_foxhis.get(key) != foxhis.get(key) for key in ("server", "database", "username", "interfaces_file", "isql_path", "password", "charset"))):
        raise RuntimeError("读取酒店名称期间西软连接配置发生变化，请重试采集。")
    if not str(latest_foxhis.get("hotel_name") or "").strip():
        latest_foxhis["hotel_name"] = name
        save_json(CONFIG_PATH, latest)
    foxhis["hotel_name"] = latest_foxhis["hotel_name"]


def project_path(value: Any, default: str | Path = ".") -> Path:
    path = Path(str(value or default))
    return (path if path.is_absolute() else PROJECT_ROOT / path).resolve()


def python_path(settings: dict[str, Any]) -> Path:
    configured = project_path(settings.get("python_path"), "runtime/python.exe")
    if configured.exists():
        return configured
    bundled = PROJECT_ROOT / "runtime" / "python.exe"
    return bundled if bundled.exists() else Path(sys.executable)


def output_path(settings: dict[str, Any]) -> Path:
    return project_path((settings.get("paths") or {}).get("output_dir"), "OTA数据")


def load_status() -> dict[str, Any]:
    default = {
        "last_run_started_at": "",
        "last_run_finished_at": "",
        "last_run_status": "never_run",
        "tasks": {},
    }
    try:
        status = load_json(STATUS_PATH, default)
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, UnicodeDecodeError):
        status = None
    if isinstance(status, dict):
        return status
    print(f"采集状态文件无法解析，将按初始状态继续：{STATUS_PATH}", file=sys.stderr)
    return default


def process_alive(pid: Any) -> bool:
    """Return whether a recorded background runner process still exists."""
    try:
        process_id = int(pid)
    except (TypeError, ValueError):
        return False
    if process_id <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, process_id)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(process_id, 0)
    except OSError:
        return False
    return True


def reconcile_stale_run() -> dict[str, Any]:
    """Finish a run whose background process disappeared without updating status."""
    status = load_status()
    if status.get("last_run_status") not in {"starting", "running", "stopping"}:
        return status
    run_process_pid = status.get("run_process_pid")
    # 定时调度器直接执行 runner.py，不会写入该 PID。没有可核验的
    # 后台 PID 时不能将仍在运行的定时批次误判为已退出。
    if not run_process_pid or process_alive(run_process_pid):
        return status

    cancelled = status.get("last_run_status") == "stopping" or RUN_STOP_PATH.exists()
    state = "cancelled" if cancelled else "failed"
    message = "已由用户中断" if cancelled else "采集进程已退出，未返回完成状态"
    for name in status.get("last_run_tasks") or []:
        task = status.setdefault("tasks", {}).get(name, {})
        if task.get("status") in {"pending", "running", "starting", "stopping"}:
            task.update(
                status=state,
                finished_at=now_text(),
                error_summary=message,
            )
    status.update(last_run_status=state, last_run_finished_at=now_text())
    status.pop("run_process_pid", None)
    status.pop("stop_requested_at", None)
    save_json(STATUS_PATH, status)
    return status


def run_stop_requested() -> bool:
    return RUN_STOP_PATH.exists()


def request_run_stop() -> bool:
    status = load_status()
    if status.get("last_run_status") not in {"starting", "running", "stopping"}:
        return False
    RUN_STOP_PATH.parent.mkdir(parents=True, exist_ok=True)
    RUN_STOP_PATH.write_text(now_text(), encoding="utf-8")
    status["last_run_status"] = "stopping"
    status["stop_requested_at"] = now_text()
    save_json(STATUS_PATH, status)
    return True


def enabled_tasks(settings: dict[str, Any]) -> list[str]:
    flags = settings.get("tasks") or {}
    result: list[str] = []
    for name, (platform, _script, _args) in TASKS.items():
        if flags.get(name, False) and task_is_available(name, platform, settings):
            result.append(name)
    return result


def active_pms_provider(settings: dict[str, Any]) -> str:
    return pms_providers.active_pms_provider(settings)


def task_is_available(name: str, platform: str, settings: dict[str, Any]) -> bool:
    return pms_providers.task_is_available(name, platform, settings)


def task_unavailable_reason(name: str, platform: str, settings: dict[str, Any]) -> str:
    return pms_providers.task_unavailable_reason(name, platform, settings)


def task_specs(name: str, settings: dict[str, Any]) -> list[tuple[str, str, list[str]]]:
    """PMS 任务由注册表展开；其余任务仍走 TASKS 注册表。"""
    specs = pms_providers.task_specs(name, settings)
    if specs is not None:
        return specs
    return [TASKS[name]]


def put_if(env: dict[str, str], key: str, value: Any) -> None:
    if value is not None and str(value).strip():
        env[key] = str(value).strip()


def internal_hotel_id(settings: dict[str, Any], platform: str | None = None) -> str:
    hotel = settings.get("hotel") or {}
    if platform == "ctrip":
        ctrip_id = (settings.get("ctrip") or {}).get("internal_hotel_id")
        if ctrip_id:
            return str(ctrip_id).strip()
    return str(hotel.get("hotel_id") or "").strip()


def configured_foxhis_accounts(foxhis: dict[str, Any]) -> list[dict[str, Any]]:
    return pms_providers.load_foxhis_accounts().complete_accounts(foxhis)


_FOXHIS_ACCOUNT_ENV = (
    ("server", "FOXHIS_SERVER"),
    ("charset", "FOXHIS_CHARSET"),
    ("isql_path", "FOXHIS_ISQL_PATH"),
    ("interfaces_file", "FOXHIS_INTERFACES_FILE"),
    ("fetch_after", "FOXHIS_FETCH_AFTER"),
    ("business_date_offset_days", "FOXHIS_BUSINESS_DATE_OFFSET_DAYS"),
    ("timeout_seconds", "FOXHIS_TIMEOUT_SECONDS"),
    ("reports", "FOXHIS_REPORTS"),
)


def _apply_single_foxhis_account(env: dict[str, str], account: dict[str, Any]) -> None:
    for key, name in _FOXHIS_ACCOUNT_ENV:
        value = account.get(key)
        if value is not None and str(value).strip():
            env[name] = str(value).strip()


def reject_unsupported_foxhis_multi_scripts(settings: dict[str, Any]) -> None:
    """多个业务库必须由会汇总的脚本采集。旧脚本会只写第一个库，并且返回成功。"""
    foxhis = settings.get("foxhis") or {}
    if len(configured_foxhis_accounts(foxhis)) < 2:
        return
    code_dir = project_path(foxhis.get("code_dir"), pms_providers.FOXHIS_DEFAULTS["code_dir"])
    common_path = code_dir / "foxhis_common.py"
    try:
        source = common_path.read_text(encoding="utf-8")
    except OSError:
        source = ""
    if (code_dir / "foxhis_multi.py").is_file() and "FOXHIS_ACCOUNTS" in source and "run_multi" in source:
        return
    raise RuntimeError("西软代码目录不支持多个业务库汇总，已停止采集，避免只写入其中一个库。")


def build_env(settings: dict[str, Any], platform: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PMS_RETENTION"] = json.dumps(retention_settings(settings))
    hotel = settings.get("hotel") or {}
    mysql = settings.get("mysql") or {}
    meituan = settings.get("meituan") or {}
    ctrip = settings.get("ctrip") or {}
    pms = settings.get("pms") or {}
    bypms = settings.get("bypms") or {}
    foxhis = settings.get("foxhis") or {}

    put_if(env, "HOTEL_OTA_PROJECT_ROOT", PROJECT_ROOT)
    put_if(env, "HOTEL_OTA_OUTPUT_DIR", output_path(settings))
    browser_dir = PROJECT_ROOT / "runtime" / "playwright-browsers"
    if browser_dir.exists():
        put_if(env, "PLAYWRIGHT_BROWSERS_PATH", browser_dir)
    put_if(env, "HOTEL_ID", internal_hotel_id(settings, platform))
    put_if(env, "HOTEL_OTA_MYSQL_HOST", mysql.get("host"))
    put_if(env, "HOTEL_OTA_MYSQL_PORT", mysql.get("port"))
    put_if(env, "HOTEL_OTA_MYSQL_USER", mysql.get("user"))
    put_if(env, "HOTEL_OTA_MYSQL_PASSWORD", mysql.get("password"))
    put_if(env, "HOTEL_OTA_MYSQL_DATABASE", mysql.get("database"))
    put_if(env, "MYSQL_HOST", mysql.get("host"))
    put_if(env, "MYSQL_PORT", mysql.get("port"))
    put_if(env, "MYSQL_USER", mysql.get("user"))
    put_if(env, "MYSQL_PASSWORD", mysql.get("password"))
    put_if(env, "MYSQL_DATABASE", mysql.get("database"))
    put_if(env, "PMS_USERNAME", pms.get("username"))
    put_if(env, "PMS_PASSWORD", pms.get("password"))
    put_if(
        env,
        "PMS_HOTEL_NAME",
        pms.get("hotel_name"),
    )
    put_if(env, "PMS_LOGIN_BASE_URL", pms.get("login_base_url"))
    put_if(env, "PMS_REPORT_BASE_URL", pms.get("report_base_url"))
    put_if(env, "PMS_SERVICE_API_BASE_URL", pms.get("service_api_base_url"))
    put_if(env, "PMS_FORECAST_API_BASE_URL", pms.get("forecast_api_base_url"))
    put_if(env, "PMS_NAVIGATION_TIMEOUT_MS", pms.get("navigation_timeout_ms"))
    put_if(env, "PMS_ACTION_TIMEOUT_MS", pms.get("action_timeout_ms"))
    put_if(env, "PMS_API_TIMEOUT_SECONDS", pms.get("api_timeout_seconds"))
    put_if(env, "BYPMS_HOTEL_NAME", bypms.get("hotel_name"))
    put_if(env, "BYPMS_COOKIE", bypms.get("cookie"))
    put_if(env, "BYPMS_STATE_URL", bypms.get("state_url"))
    put_if(env, "BYPMS_ROOM_MASTER_URL", bypms.get("room_master_url"))
    put_if(env, "BYPMS_CHANNEL_MAPPING_URL", bypms.get("channel_mapping_url"))
    put_if(env, "BYPMS_DAILY_REPORT_URL", bypms.get("daily_report_url"))
    put_if(env, "BYPMS_MONTHLY_REPORT_URL", bypms.get("monthly_report_url"))
    put_if(env, "BYPMS_CONTRACT_URL", bypms.get("contract_url"))
    put_if(env, "BYPMS_CLASSIFICATION_URL", bypms.get("classification_url"))
    put_if(env, "BYPMS_PAYMENT_URL", bypms.get("payment_url"))
    put_if(env, "BYPMS_TIMEOUT_SECONDS", bypms.get("timeout_seconds"))

    if platform in {"meituan_pms", "meituan_rezen"}:
        config = settings.get("meituan_pms") or {}
        env["HOTEL_ID"] = internal_hotel_id(settings)
        env["MEITUAN_PMS_HOTEL_NAME"] = str(config.get("hotel_name") or "").strip()
        env["MEITUAN_PMS_ORG_ID"] = str(config.get("org_id") or "").strip()
        env["MEITUAN_PMS_COOKIE"] = str(config.get("cookie") or "").strip()
        env["MEITUAN_PMS_TAKEOVER_DATE"] = str(config.get("takeover_date") or "").strip()
    if platform == "bdx":
        config = settings.get("bdx") or {}
        for key in ("hotel_code", "username", "hotel_name"):
            env[f"BDX_PMS_{key.upper()}"] = str(config.get(key) or "").strip()
        env["BDX_PMS_PASSWORD"] = str(config.get("password") or "")
    if platform == "quhuhu":
        config = settings.get("quhuhu") or {}
        for key in ("username", "hotel_name"):
            env[f"QUHUHU_PMS_{key.upper()}"] = str(config.get(key) or "").strip()
        env["QUHUHU_PMS_PASSWORD"] = str(config.get("password") or "")
    if platform in {"xuanzhu", "zhuzher"}:
        config = settings.get(platform) or {}
        for field in ("cookie", "hotel_code", "hotel_name"):
            env[f"{platform}_{field}".upper()] = str(config.get(field) or "").strip()
        if platform == "zhuzher":
            env["ZHUZHER_REPORT_COOKIE"] = str(config.get("report_cookie") or "").strip()
    if platform in {"rezen", "meituan_rezen"}:
        config = settings.get("rezen") or {}
        env["HOTEL_ID"] = internal_hotel_id(settings)
        env["REZEN_HOTEL_NAME"] = str(config.get("hotel_name") or "").strip()
        env["REZEN_HOTEL_CODE"] = str(config.get("hotel_code") or "").strip()
        env["REZEN_BASE_URL"] = str(config.get("base_url") or "https://one.rezen.tech").strip()
        env["REZEN_SESSION"] = str(config.get("session_token") or "").strip()
        env["REZEN_PROFILE_DIR"] = str(config.get("profile_dir") or "").strip()
        env["REZEN_VIEW_DAYS"] = str(config.get("view_days") or 15)
        env["REZEN_INCLUDE_TAX"] = str(config.get("include_tax") or "1").strip()

    # Foxhis X5：Sybase 直连（子进程调 isql），口令与 MySQL 一样纳入日志脱敏
    env["FOXHIS_HOTEL_NAME"] = str(foxhis.get("hotel_name") or "").strip()
    put_if(env, "FOXHIS_ISQL_PATH", foxhis.get("isql_path"))
    put_if(env, "FOXHIS_INTERFACES_FILE", foxhis.get("interfaces_file"))
    put_if(env, "FOXHIS_SERVER", foxhis.get("server"))
    put_if(env, "FOXHIS_DATABASE", foxhis.get("database"))
    put_if(env, "FOXHIS_USERNAME", foxhis.get("username"))
    put_if(env, "FOXHIS_PASSWORD", foxhis.get("password"))
    put_if(env, "FOXHIS_CHARSET", foxhis.get("charset"))
    put_if(env, "FOXHIS_FETCH_AFTER", foxhis.get("fetch_after"))
    put_if(env, "FOXHIS_BUSINESS_DATE_OFFSET_DAYS", foxhis.get("business_date_offset_days"))
    put_if(env, "FOXHIS_TIMEOUT_SECONDS", foxhis.get("timeout_seconds"))
    reports = foxhis.get("reports")
    if isinstance(reports, (list, tuple)):
        put_if(env, "FOXHIS_REPORTS", ",".join(str(item) for item in reports))
    else:
        put_if(env, "FOXHIS_REPORTS", reports)
    env.pop("FOXHIS_ACCOUNTS", None)
    if platform == "foxhis":
        foxhis_accounts = configured_foxhis_accounts(foxhis)
        if isinstance(foxhis.get("accounts"), list) and foxhis_accounts:
            put_if(env, "FOXHIS_DATABASE", foxhis_accounts[0]["database"])
            put_if(env, "FOXHIS_USERNAME", foxhis_accounts[0]["username"])
            put_if(env, "FOXHIS_PASSWORD", foxhis_accounts[0]["password"])
            if len(foxhis_accounts) == 1:
                _apply_single_foxhis_account(env, foxhis_accounts[0])
        if len(foxhis_accounts) >= 2:
            env["FOXHIS_ACCOUNTS"] = json.dumps(foxhis_accounts, ensure_ascii=False)

    # 余乐通 E8HotelMis：SQL Server 直连（子进程调 sqlcmd），口令与 Foxhis 一样纳入日志脱敏
    yolo = settings.get("yolo") or {}
    env["YOLO_HOTEL_NAME"] = str(yolo.get("hotel_name") or "").strip()
    put_if(env, "YOLO_CLI_PATH", yolo.get("cli_path"))
    put_if(env, "YOLO_SERVER", yolo.get("server"))
    put_if(env, "YOLO_DATABASE", yolo.get("database"))
    put_if(env, "YOLO_USERNAME", yolo.get("username"))
    put_if(env, "YOLO_PASSWORD", yolo.get("password"))
    put_if(env, "YOLO_CHARSET", yolo.get("charset"))
    put_if(env, "YOLO_FETCH_AFTER", yolo.get("fetch_after"))
    put_if(env, "YOLO_BUSINESS_DATE_OFFSET_DAYS", yolo.get("business_date_offset_days"))
    put_if(env, "YOLO_TIMEOUT_SECONDS", yolo.get("timeout_seconds"))

    put_if(env, "MEITUAN_HOTEL_NAME", meituan.get("hotel_name"))
    put_if(env, "MEITUAN_POI_ID", meituan.get("poi_id"))
    put_if(env, "MEITUAN_PARTNER_ID", meituan.get("partner_id"))
    put_if(env, "MEITUAN_BIZ_ACCOUNT_ID", meituan.get("biz_account_id"))
    put_if(env, "MEITUAN_EB_COOKIE", meituan.get("eb_cookie"))
    put_if(env, "MEITUAN_ME_COOKIE", meituan.get("me_cookie"))
    env["MEITUAN_PROMOTION_COOKIE"] = str(meituan.get("promotion_cookie") or "").strip()
    env["MEITUAN_HIGHLIGHTS_COOKIE"] = str(meituan.get("highlights_cookie") or "").strip()
    env["MEITUAN_PUBLIC_WELFARE_COOKIE"] = str(meituan.get("public_welfare_cookie") or "").strip()
    put_if(env, "MEITUAN_REVIEW_RANKING_URL", meituan.get("review_ranking_url"))
    put_if(env, "MEITUAN_REVIEW_DETAIL_URL", meituan.get("review_detail_url"))
    put_if(env, "MEITUAN_DIANPING_REVIEW_DETAIL_URL", meituan.get("dianping_review_detail_url"))
    put_if(env, "MEITUAN_CALC_PRICE_URL", meituan.get("calc_price_url"))
    put_if(env, "MEITUAN_PRICE_STATUS_URL", meituan.get("price_status_url"))
    put_if(env, "MEITUAN_PRICE_STATUS_PAYLOAD_FILE", meituan.get("price_status_payload_file"))

    put_if(env, "CTRIP_HOTEL_NAME", ctrip.get("hotel_name"))
    put_if(env, "CTRIP_HOTEL_ID", ctrip.get("hotel_id"))
    put_if(env, "CTRIP_COOKIE", ctrip.get("cookie"))
    put_if(env, "CTRIP_GET_HOTEL_RATING_URL", ctrip.get("rating_url"))
    put_if(env, "CTRIP_GET_COMMENT_LIST_URL", ctrip.get("comment_list_url"))
    put_if(env, "CTRIP_GET_PRO_BATCH_URL", ctrip.get("promotion_url"))
    put_if(env, "CTRIP_GOODS_QUERY_URL", ctrip.get("goods_query_url"))
    return env


def secret_values(settings: dict[str, Any]) -> list[str]:
    values: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                is_signed_url = "url" in key.lower() and isinstance(item, str) and "mtgsig=" in item
                if any(word in key.lower() for word in ("cookie", "password", "token")) or is_signed_url:
                    if isinstance(item, str) and len(item) >= 8:
                        values.append(item)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(settings)
    return sorted(set(values), key=len, reverse=True)


def sanitize(text: str, settings: dict[str, Any]) -> str:
    for value in secret_values(settings):
        text = text.replace(value, "[REDACTED]")
    return text


def script_path(settings: dict[str, Any], platform: str, filename: str) -> Path:
    # PMS 平台统一走注册表，新增平台不需要在这里加分支
    resolved = pms_providers.script_path(settings, platform, filename)
    if resolved is not None:
        return resolved
    paths = settings.get("paths") or {}
    if platform == "meituan":
        return project_path(paths.get("meituan_code_dir"), "美团OTA数据采集代码") / filename
    if platform == "ctrip":
        return project_path(paths.get("ctrip_code_dir"), "携程OTA数据采集代码") / filename
    # 注意：这里以前是 else 落到「携程」目录，未注册的平台会被静默解析到错误位置
    raise KeyError(f"未注册的平台，无法解析脚本路径：{platform}")


def task_timeout(settings: dict[str, Any], platform: str) -> int:
    registered = pms_providers.task_timeout(settings, platform)
    if registered is not None:
        return registered
    return int((settings.get("service") or {}).get("timeout_seconds") or 300)


def run_task(name: str, settings: dict[str, Any], status: dict[str, Any]) -> dict[str, Any]:
    if name not in TASKS:
        raise KeyError(f"Unknown task: {name}")

    platform, _filename, _extra_args = TASKS[name]
    py = str(python_path(settings))
    base_dir = project_path((settings.get("paths") or {}).get("base_dir"), ".")
    started = now_text()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / f"{datetime.now():%Y%m%d}_{name}.log"

    result = {
        "name": name,
        "status": "running",
        "started_at": started,
        "finished_at": "",
        "duration_seconds": 0,
        "return_code": None,
        "error_summary": "",
        "log_path": str(log_path),
    }
    status.setdefault("tasks", {})[name] = result
    save_json(STATUS_PATH, status)

    if not task_is_available(name, platform, settings):
        result.update(
            status="failed",
            finished_at=now_text(),
            error_summary=task_unavailable_reason(name, platform, settings),
        )
        save_json(STATUS_PATH, status)
        return result

    specs = task_specs(name, settings)
    resolved_specs = [
        (item_platform, script_path(settings, item_platform, filename), extra_args)
        for item_platform, filename, extra_args in specs
    ]
    missing = next((script for _platform, script, _args in resolved_specs if not script.exists()), None)
    if missing and name != "pms_fetch":
        result.update(status="failed", finished_at=now_text(), error_summary=f"Script not found: {missing}")
        save_json(STATUS_PATH, status)
        return result

    begin = datetime.now()
    try:
        check_separately = False
        try:
            ensure_task_tables(name, settings, resolved_specs)
        except Exception:
            if name != "pms_fetch" or active_pms_provider(settings) != "xuanzhu":
                raise
            # 一张表建表失败时，改在各自子任务内检查，避免中止整轮。
            check_separately = True
        if name == "pms_fetch":
            if active_pms_provider(settings) == "foxhis":
                ensure_foxhis_hotel_name(settings)
                reject_unsupported_foxhis_multi_scripts(settings)
            from pms_subtasks import run_pms_subtasks
            run_pms_subtasks(resolved_specs, settings, status, result, py, base_dir, log_path,
                             sys.modules[__name__], check_separately=check_separately)
        else:
            for index, (item_platform, script, extra_args) in enumerate(resolved_specs):
                if index:
                    with log_path.open("a", encoding="utf-8") as log:
                        log.write(f"\n\n=== PMS 子采集：{script.name} ===\n")
                task_started = time.time_ns()
                completed = run_streamed(
                    [py, str(script), *extra_args],
                    cwd=str(script.parent if item_platform == "pms" else base_dir),
                    env=build_env(settings, item_platform),
                    timeout=(max(7200, task_timeout(settings, item_platform))
                             if name in {"ctrip_order_detail", "meituan_order_detail"}
                             else task_timeout(settings, item_platform)),
                    log_path=log_path,
                    append=index > 0,
                    transform=lambda line: sanitize(line, settings),
                    should_cancel=run_stop_requested,
                )
                result["return_code"] = completed.return_code
                if item_platform in {"meituan", "ctrip"}:
                    import ota_login_alerts

                    ota_login_alerts.record_task_result(
                        settings, item_platform, name, completed.return_code, completed.output_tail, task_started,
                    )
                if completed.return_code:
                    result["status"] = "failed"
                    message = first_error_line(completed.output_tail)
                    if item_platform in {"meituan", "ctrip"}:
                        message = ota_login_alerts.public_error(message)
                    result["error_summary"] = message or f"{script.name}: return_code={completed.return_code}"
                    break
                if item_platform == "bypms" and script.name == "bypms_daily_report_data.py":
                    if backfill_bypms_hotel_name_from_summary(settings):
                        with log_path.open("a", encoding="utf-8") as log:
                            log.write("ByPMS hotel name identified and saved to local configuration.\n")
            else:
                result["status"] = "success"
                enrich_room_type_ids(name, settings, log_path)
    except ProcessTimeoutError as exc:
        result["status"] = "failed"
        result["error_summary"] = f"timeout after {exc.timeout}s"
    except ProcessCancelledError:
        result["status"] = "cancelled"
        result["error_summary"] = "已由用户中断"
    except Exception as exc:
        result["status"] = "failed"
        result["error_summary"] = str(exc)

    result["finished_at"] = now_text()
    result["duration_seconds"] = round((datetime.now() - begin).total_seconds(), 2)
    status.setdefault("tasks", {})[name] = result
    save_json(STATUS_PATH, status)
    return result


def first_error_line(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    markers = ("error:", "exception", "traceback", "失败", "错误", "timeout")
    for text in reversed(lines):
        lowered = text.lower()
        if any(marker in lowered for marker in markers) and not text.startswith("File "):
            return text[:300]
    for text in reversed(lines):
        if text.startswith("- ") or text == "Call log:":
            continue
        if text:
            return text[:300]
    return ""


def enrich_room_type_ids(name: str, settings: dict[str, Any], log_path: Path) -> None:
    if name == "pms_fetch" and active_pms_provider(settings) in {"meituan_pms", "huiyun", "rezen", "meituan_rezen", "bdx", "quhuhu", "xuanzhu", "zhuzher"}:
        return  # 这些平台在各自写入器中精确映射。
    try:
        product_message = ""
        if name == "ctrip_goods_price":
            import mapping_product_sync
            import price_tasks

            with price_tasks.connection(settings) as conn, conn.cursor() as cur:
                product_stats = mapping_product_sync.sync_ctrip_products(cur)
                conn.commit()
            product_message = f"[room_mapping] ctrip_products={product_stats}\n"

        import room_type_enrichment

        stats = room_type_enrichment.enrich_for_task(settings, name)
        if not stats:
            return
        matched = sum(
            item["matched_by_product"] + item["matched_by_name"] for item in stats.values()
        )
        message = f"\n{product_message}[room_type_id] tables={len(stats)} matched={matched}\n"
    except Exception as exc:
        message = f"\n[room_type_id] warning: {exc}\n"
    with log_path.open("a", encoding="utf-8") as file:
        file.write(message)


def pending_result(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "status": "pending",
        "started_at": "",
        "finished_at": "",
        "duration_seconds": 0,
        "return_code": None,
        "error_summary": "",
        "log_path": "",
    }


def cancelled_result(name: str) -> dict[str, Any]:
    result = pending_result(name)
    result.update(status="cancelled", finished_at=now_text(), error_summary="已由用户中断")
    return result


def run_once(task_names: list[str] | None = None) -> dict[str, Any]:
    from update_guard import ensure_not_updating
    with config_transaction.transaction(CONFIG_PATH):
        ensure_not_updating()
        config_transaction.check_writable(CONFIG_PATH)
        settings = load_settings()
        status = load_status()
        tasks = task_names or enabled_tasks(settings)
        status["last_run_started_at"] = now_text()
        status["last_run_finished_at"] = ""
        status["last_run_status"] = "running"
        status["last_run_tasks"] = tasks
        for name in tasks:
            status.setdefault("tasks", {})[name] = pending_result(name)
        save_json(STATUS_PATH, status)

    results = []
    cancelled = False
    try:
        for index, name in enumerate(tasks):
            if run_stop_requested():
                cancelled = True
                for pending_name in tasks[index:]:
                    status.setdefault("tasks", {})[pending_name] = cancelled_result(pending_name)
                save_json(STATUS_PATH, status)
                break
            result = run_task(name, settings, status)
            results.append(result)
            if result["status"] == "cancelled" or run_stop_requested():
                cancelled = True
                for pending_name in tasks[index + 1:]:
                    status.setdefault("tasks", {})[pending_name] = cancelled_result(pending_name)
                save_json(STATUS_PATH, status)
                break
        status = load_status()
        status["last_run_finished_at"] = now_text()
        status["last_run_status"] = "cancelled" if cancelled else (
            "success" if all(item["status"] == "success" for item in results) else "partial_failed"
        )
        status.pop("run_process_pid", None)
        status.pop("stop_requested_at", None)
        save_json(STATUS_PATH, status)
        return status
    finally:
        RUN_STOP_PATH.unlink(missing_ok=True)


def config_warnings(settings: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    py = python_path(settings)
    if not py.exists():
        warnings.append(f"Python path not found: {py}")
    for platform, key in (("meituan", "meituan_code_dir"), ("ctrip", "ctrip_code_dir")):
        if not (settings.get(platform) or {}).get("enabled", True):
            continue
        default = "美团OTA数据采集代码" if platform == "meituan" else "携程OTA数据采集代码"
        code_dir = project_path((settings.get("paths") or {}).get(key), default)
        if not code_dir.exists():
            warnings.append(f"{platform} code dir not found: {code_dir}")
    pms = settings.get("pms") or {}
    if pms.get("enabled", True):
        pms_script = script_path(settings, "pms", "fetch_main.py")
        if not pms_script.exists():
            warnings.append(f"pms entry script not found: {pms_script}")
        if not pms.get("username"):
            warnings.append("PMS username is empty.")
        if not pms.get("password"):
            warnings.append("PMS password is empty.")
    bypms = settings.get("bypms") or {}
    if bypms.get("enabled", False):
        script = script_path(settings, "bypms", "bypms_room_status_data.py")
        if not script.exists():
            warnings.append(f"bypms entry script not found: {script}")
        if not bypms.get("cookie"):
            warnings.append("BYPMS_COOKIE is empty; Bypms collection cannot run.")
    foxhis = settings.get("foxhis") or {}
    if foxhis.get("enabled", False):
        for key in ("isql_path", "interfaces_file", "server", "database", "username"):
            if not foxhis.get(key):
                warnings.append(f"Foxhis {key} is empty; please complete its read-only connection settings.")
    dual = active_pms_provider(settings) == "meituan_rezen"
    if (settings.get("meituan_pms") or {}).get("enabled", False):
        for key in (("cookie", "org_id") if dual else ("cookie", "hotel_name", "org_id")):
            if not (settings.get("meituan_pms") or {}).get(key):
                warnings.append(f"Meituan PMS {key} is empty; collection cannot run.")
    bdx = settings.get("bdx") or {}
    if bdx.get("enabled") and not all(bdx.get(key) for key in ("hotel_code", "username", "password")):
        warnings.append("北斗星 PMS 缺少酒店编号、账号或密码，请先在配置页登录并保存。")
    quhuhu = settings.get("quhuhu") or {}
    if quhuhu.get("enabled") and not all(quhuhu.get(key) for key in ("username", "password")):
        warnings.append("去呼呼 PMS 缺少账号或密码，请先在配置页登录并保存。")
    if not dual and (settings.get("rezen") or {}).get("enabled", False) and not (settings.get("rezen") or {}).get("hotel_name"):
        warnings.append("Rezen hotel_name is empty; collection cannot run.")
    if dual and not (settings.get("rezen") or {}).get("hotel_code"):
        warnings.append("请在配置页检查 Rezen 连接并绑定酒店编号。")
    if (settings.get("meituan") or {}).get("enabled", True) and not (settings.get("meituan") or {}).get("me_cookie"):
        warnings.append("MEITUAN_ME_COOKIE is empty; Meituan collection cannot run.")
    if (settings.get("ctrip") or {}).get("enabled", True) and not (settings.get("ctrip") or {}).get("cookie"):
        warnings.append("CTRIP_COOKIE is empty; Ctrip collection cannot run.")
    if not (settings.get("mysql") or {}).get("password"):
        warnings.append("MySQL password is empty; original script fallback or environment may be used.")
    return warnings


def print_status() -> None:
    settings = load_settings()
    data = load_status()
    data["config_warnings"] = config_warnings(settings)
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description="Hotel OTA collection runner.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run-once")
    task_parser = sub.add_parser("run-task")
    task_parser.add_argument("task", choices=sorted(TASKS))
    sub.add_parser("status")
    args = parser.parse_args()

    if args.command == "run-once":
        result = run_once()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("last_run_status") == "success" else 2
    elif args.command == "run-task":
        result = run_once([args.task])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("last_run_status") == "success" else 2
    elif args.command == "status":
        print_status()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
