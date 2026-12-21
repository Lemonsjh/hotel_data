#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PMS provider 注册表

把「PMS 厂商二选一」收敛成一处定义，供 runner / panel / config_schema 共同读取。

新增平台只需在这里加一个条目，其余三处不再散落 if/else。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent          # OTA采集服务
PROJECT_ROOT = ROOT.parent

DEFAULT_PROVIDER = "byh"
FOXHIS_DEFAULTS = {
    "enabled": False, "hotel_name": "", "username": "", "password": "",
    "code_dir": "OTA采集服务/foxhis_pms", "isql_path": "", "interfaces_file": "",
    "server": "", "database": "", "charset": "cp936", "fetch_after": "03:30",
    "business_date_offset_days": 1,
    "reports": "room_status,room_revenue,jl01,jy01,jy03,jl11,jd01",
    "timeout_seconds": 600,
}
HUIYUN_DEFAULTS = {
    "enabled": False, "hotel_name": "",
    "client_path": "C:/CshisNetProgram/Main/MainShellApp.exe",
}
BDX_DEFAULTS = {"enabled": False, "hotel_code": "", "username": "", "password": "", "hotel_name": ""}
QUHUHU_DEFAULTS = {"enabled": False, "username": "", "password": "", "hotel_name": ""}
XUANZHU_DEFAULTS = {"enabled": False, "hotel_name": "", "hotel_code": "", "cookie": ""}
ZHUZHER_DEFAULTS = {"enabled": False, "cookie": "", "report_cookie": "", "hotel_code": "", "hotel_name": ""}
YOLO_DEFAULTS = {
    "enabled": False, "hotel_name": "", "username": "", "password": "",
    "code_dir": "yolo_pms", "cli_path": "",
    "server": "127.0.0.1,8829", "database": "Yolo880_Hotel", "charset": "cp936",
    "fetch_after": "07:00", "business_date_offset_days": 1, "timeout_seconds": 300,
}
REZEN_DEFAULTS = {
    "enabled": False, "hotel_name": "", "hotel_code": "", "base_url": "https://one.rezen.tech",
    "session_token": "", "profile_dir": "", "view_days": 15, "include_tax": "1",
}
DUAL_DEFAULTS = {"enabled": False}
DUAL_PARTNERS = {"meituan_rezen": ("meituan_pms", "rezen")}


def project_path(value: Any, default: str | Path = ".") -> Path:
    path = Path(str(value or default))
    return (path if path.is_absolute() else PROJECT_ROOT / path).resolve()


def byh_path(value: Any = None) -> Path:
    """兼容本项目旧目录配置；不改写配置，不重定向外部自定义目录。"""
    path = project_path(str(value).replace("\\", "/") if value else None,
                        "别样红PMS数据采集代码/PMS登录")
    legacy = PROJECT_ROOT / "正式数据抓取-PMS（别样红）"
    current = PROJECT_ROOT / "别样红PMS数据采集代码"
    try:
        relative = path.relative_to(legacy)
    except ValueError:
        return path
    return current / relative if current.is_dir() else path


# ---------------------------------------------------------------------------
# 注册表
#
# scripts=None  → 该平台只有一个入口脚本（别样红）
# scripts=[...] → 一个 pms_fetch 任务展开成多张报表脚本（宝寓 / Foxhis）
#
# cwd_from_script=True  → 子进程工作目录用脚本所在目录（别样红的既有行为）
# ---------------------------------------------------------------------------

PMS_PROVIDERS: dict[str, dict[str, Any]] = {
    "byh": {
        "label": "别样红 PMS",
        "short_label": "别样红 PMS",
        "platform": "pms",
        "config_key": "pms",
        "card_key": "pms",
        "badge": "PMS",
        "default_code_dir": "别样红PMS数据采集代码/PMS登录",
        "cwd_from_script": True,
        "entry_script": "fetch_main.py",
        "entry_args": [],
        "timeout_seconds": 900,
        "scripts": None,
        "probe_action": "",
        "channel": "http",
    },
    "bypms": {
        "label": "宝寓 PMS",
        "short_label": "宝寓 PMS",
        "platform": "bypms",
        "config_key": "bypms",
        "card_key": "bypms",
        "badge": "BYPMS",
        "default_code_dir": "宝寓PMS数据采集代码",
        "cwd_from_script": False,
        "entry_script": "",
        "entry_args": [],
        "timeout_seconds": 120,
        "scripts": [
            ("bypms", "bypms_room_status_data.py", []),
            ("bypms", "bypms_channel_mapping_data.py", []),
            ("bypms", "bypms_rs01_data.py", []),
            ("bypms", "bypms_daily_report_data.py", []),
            ("bypms", "bypms_jl11_data.py", []),
            ("bypms", "bypms_jy03_data.py", []),
            ("bypms", "bypms_jd01_data.py", []),
            ("bypms", "bypms_jd02_data.py", []),
        ],
        "probe_action": "",
        "channel": "http",
    },
    "foxhis": {
        "label": "西软 Foxhis",
        "short_label": "Foxhis",
        "platform": "foxhis",
        "config_key": "foxhis",
        "card_key": "foxhis",
        "badge": "FOXHIS",
        "default_code_dir": "OTA采集服务/foxhis_pms",
        "cwd_from_script": False,
        # 多脚本平台必须留空：script_path 里 entry_script 优先级高于报表文件名，
        # 一旦填了就会把所有报表都解析到同一个入口脚本上。
        "entry_script": "",
        "entry_args": [],
        # 报表查询比 HTTP 慢，且跨网段，独立给更宽的超时
        "timeout_seconds": 600,
        "scripts": [
            ("foxhis", "foxhis_room_status_data.py", []),
            ("foxhis", "foxhis_room_revenue_data.py", []),
            ("foxhis", "foxhis_jl01_data.py", []),
            ("foxhis", "foxhis_jy01_data.py", []),
            ("foxhis", "foxhis_jy03_data.py", []),
            ("foxhis", "foxhis_jl11_data.py", []),
            ("foxhis", "foxhis_jd01_data.py", []),
        ],
        # 配置页上的「从本机客户端自动读取」按钮
        "probe_action": "/detect-foxhis",
        "channel": "tds",
    },
    "yolo": {
        "label": "余乐通 E8HotelMis",
        "short_label": "余乐通",
        "platform": "yolo",
        "config_key": "yolo",
        "card_key": "yolo",
        "badge": "YOLO",
        "default_code_dir": "yolo_pms",
        "cwd_from_script": False,
        # 与 foxhis 同理：多脚本平台入口必须留空，否则所有报表解析到同一个文件
        "entry_script": "",
        "entry_args": [],
        "timeout_seconds": 300,
        "scripts": [
            ("yolo", "yolo_daily_report_data.py", []),
            ("yolo", "yolo_jl11_data.py", []),
            ("yolo", "yolo_room_status_data.py", []),
            ("yolo", "yolo_jd01_data.py", []),
            ("yolo", "yolo_rs01_data.py", []),
            ("yolo", "yolo_jy03_data.py", []),
            ("yolo", "yolo_jd02_data.py", []),
        ],
        # 配置页上的「探测本机 SQL Server 客户端」按钮
        "probe_action": "/detect-yolo",
        "channel": "sqlserver",
    },
    "meituan_pms": {
        "label": "美团 PMS", "short_label": "美团 PMS",
        "platform": "meituan_pms", "config_key": "meituan_pms",
        "card_key": "meituan_pms", "badge": "MEITUAN PMS",
        "default_code_dir": "meituan_pms", "cwd_from_script": False,
        "entry_script": "", "entry_args": [], "timeout_seconds": 120,
        "scripts": [("meituan_pms", "collector.py", []), ("meituan_pms", "daily_report.py", []),
                    ("meituan_pms", "monthly_report.py", []), ("meituan_pms", "performance_report.py", []),
                    ("meituan_pms", "booking_report.py", []), ("meituan_pms", "classification_report.py", []),
                    ("meituan_pms", "room_performance_report.py", []), ("meituan_pms", "revenue_report.py", []),
                    ("meituan_pms", "guest_report.py", [])],
        "probe_action": "", "channel": "http",
    },
    "huiyun": {
        "label": "慧云 PMS", "short_label": "慧云 PMS",
        "platform": "huiyun", "config_key": "huiyun", "card_key": "huiyun", "badge": "HUIYUN PMS",
        "default_code_dir": "huiyun_pms", "cwd_from_script": False,
        "entry_script": "", "entry_args": [],
        "scripts": [("huiyun", "collector.py", []), ("huiyun", "booking_report.py", []),
                    ("huiyun", "guest_report.py", []), ("huiyun", "daily_report.py", []),
                    ("huiyun", "monthly_report.py", []), ("huiyun", "revenue_report.py", []),
                    ("huiyun", "room_performance_report.py", []), ("huiyun", "classification_report.py", [])],
        "timeout_seconds": 300, "probe_action": "", "channel": "desktop",
    },
    "bdx": {
        "label": "北斗星 PMS", "short_label": "北斗星 PMS",
        "platform": "bdx", "config_key": "bdx", "card_key": "bdx", "badge": "BDX PMS",
        "default_code_dir": "bdx_pms", "cwd_from_script": False,
        "entry_script": "", "entry_args": [], "timeout_seconds": 120,
        "scripts": [("bdx", "collector.py", []), ("bdx", "booking_report.py", []),
                    ("bdx", "room_performance_report.py", []), ("bdx", "classification_report.py", []),
                    ("bdx", "daily_report.py", []), ("bdx", "monthly_report.py", []),
                    ("bdx", "revenue_report.py", []), ("bdx", "guest_report.py", [])],
        "probe_action": "", "channel": "http",
    },
    "quhuhu": {
        "label": "去呼呼 PMS", "short_label": "去呼呼",
        "platform": "quhuhu", "config_key": "quhuhu", "card_key": "quhuhu", "badge": "QUHUHU PMS",
        "default_code_dir": "quhuhu_pms", "cwd_from_script": False,
        "entry_script": "", "entry_args": [], "timeout_seconds": 120,
        "scripts": [("quhuhu", "ota_mapping_report.py", []), ("quhuhu", "collector.py", []),
                    ("quhuhu", "booking_report.py", []), ("quhuhu", "daily_report.py", []),
                    ("quhuhu", "monthly_report.py", []), ("quhuhu", "room_performance_report.py", []),
                    ("quhuhu", "classification_report.py", []), ("quhuhu", "revenue_report.py", []),
                    ("quhuhu", "guest_report.py", [])],
        "probe_action": "", "channel": "http",
    },
    "xuanzhu": {
        "label": "选住 PMS", "short_label": "选住 PMS",
        "platform": "xuanzhu", "config_key": "xuanzhu", "card_key": "xuanzhu", "badge": "XUANZHU PMS",
        "default_code_dir": "xuanzhu_pms", "cwd_from_script": False,
        "entry_script": "", "entry_args": [], "scripts": [
            ("xuanzhu", f"xuanzhu_{name}.py", [])
            for name in ("room_status", "jd01", "jy01", "jl01", "jy03", "jl11", "rs01", "jd02", "ota_mapping")
        ],
        "probe_action": "", "channel": "http", "timeout_seconds": 120,
    },
    "zhuzher": {
        "label": "住哲云 PMS", "short_label": "住哲云",
        "platform": "zhuzher", "config_key": "zhuzher", "card_key": "zhuzher", "badge": "ZHUZHER PMS",
        "default_code_dir": "zhuzher_pms", "cwd_from_script": False,
        "timeout_seconds": 120,
        "entry_script": "", "entry_args": [], "scripts": [("zhuzher", "collector.py", []),
                                                         ("zhuzher", "daily_report.py", []),
                                                         ("zhuzher", "room_performance_report.py", []),
                                                         ("zhuzher", "monthly_report.py", []),
                                                         ("zhuzher", "classification_report.py", []),
                                                         ("zhuzher", "booking_report.py", []),
                                                         ("zhuzher", "revenue_report.py", []),
                                                         ("zhuzher", "guest_report.py", [])],
        "probe_action": "", "channel": "http",
    },
    "rezen": {
        "label": "Rezen One", "short_label": "Rezen",
        "platform": "rezen", "config_key": "rezen", "card_key": "rezen", "badge": "REZEN",
        "default_code_dir": "rezen_pms", "cwd_from_script": False,
        "entry_script": "", "entry_args": [], "timeout_seconds": 180,
        "scripts": [("rezen", "collector.py", [])],
        "probe_action": "", "channel": "http",
    },
    "meituan_rezen": {
        "label": "美团 PMS + Rezen", "short_label": "美团+Rezen",
        "platform": "meituan_rezen", "config_key": "meituan_rezen",
        "card_key": "meituan_rezen", "badge": "MEITUAN+REZEN",
        "default_code_dir": "pms_dual", "cwd_from_script": False,
        "entry_script": "", "entry_args": [], "timeout_seconds": 300,
        "scripts": [("meituan_rezen", "room_status.py", []),
                    ("meituan_rezen", "daily_report.py", []),
                    ("meituan_rezen", "monthly_report.py", []),
                    ("meituan_rezen", "performance_report.py", []),
                    ("meituan_rezen", "room_performance_report.py", []),
                    ("meituan_rezen", "classification_report.py", []),
                    ("meituan_rezen", "revenue_report.py", []),
                    ("meituan_rezen", "booking_report.py", []),
                    ("meituan_rezen", "guest_report.py", [])],
        "probe_action": "", "channel": "http",
    },
}


# ---------------------------------------------------------------------------
# 分发逻辑（与改造前的单平台行为保持一致）
# ---------------------------------------------------------------------------


def active_pms_provider(settings: dict[str, Any]) -> str:
    raw = str((settings.get("pms") or {}).get("provider") or DEFAULT_PROVIDER).strip().lower()
    return raw if raw in PMS_PROVIDERS else DEFAULT_PROVIDER


def normalize_provider(settings: dict[str, Any]) -> tuple[str, bool]:
    """
    规范化 pms.provider。

    这里必须与 active_pms_provider 区分开：后者对非法值一律回落 DEFAULT_PROVIDER，
    用在分发路径上；而本函数用于 load_settings 的「读档修正」，要保持原有语义——
    非法值时按各平台 enabled 推断，而不是无脑回落默认平台。

    返回 (provider, changed)。
    """
    raw = (settings.get("pms") or {}).get("provider")
    key = str(raw or "").strip().lower()
    if key in PMS_PROVIDERS:
        return key, False
    # 非法值：优先推断到显式启用了的非默认平台（保持改造前「bypms.enabled 则选 bypms」的行为）
    for candidate, spec in PMS_PROVIDERS.items():
        if candidate != DEFAULT_PROVIDER and (settings.get(spec["config_key"]) or {}).get("enabled"):
            return candidate, True
    return DEFAULT_PROVIDER, True


def enabled_provider_keys(selected: str) -> set[str]:
    """美团 + Rezen 是同一家酒店的两侧，其余平台仍然只启用一个。"""
    return {selected, *DUAL_PARTNERS.get(selected, ())}


def uses_meituan_pms_login(provider: str) -> bool:
    """美团 PMS 的 Edge 登录同时服务于单独的美团 PMS，以及美团 + Rezen。"""
    return "meituan_pms" in enabled_provider_keys(provider)


def enforce_exclusive_enable(settings: dict[str, Any], selected: str) -> bool:
    """同一时刻只允许一个 PMS 平台启用；美团 + Rezen 同时保留两侧登录配置。返回是否有变更。"""
    changed = False
    kept = enabled_provider_keys(selected)
    for key, spec in PMS_PROVIDERS.items():
        if key == selected:
            continue
        section = settings.setdefault(spec["config_key"], {})
        should = key in kept
        if bool(section.get("enabled")) != should:
            section["enabled"] = should
            changed = True
    return changed


def load_foxhis_accounts():
    """账号配置读取仓库里的模块，不使用西软采集目录里的旧副本。"""
    name = "hotel_foxhis_accounts"
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    path = ROOT / "foxhis_pms" / "foxhis_accounts.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"缺少西软业务库模块：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def provider_spec(provider: str) -> dict[str, Any]:
    return PMS_PROVIDERS.get(provider) or PMS_PROVIDERS[DEFAULT_PROVIDER]


def zhuzher_target(settings):
    return [(settings.get("zhuzher") or {}).get("hotel_code"),
            (settings.get("hotel") or {}).get("hotel_id"),
            (settings.get("mysql") or {}).get("database")]


def task_is_available(name: str, platform: str, settings: dict[str, Any]) -> bool:
    if name != "pms_fetch":
        return (settings.get(platform) or {}).get("enabled", True)
    provider = active_pms_provider(settings)
    spec = PMS_PROVIDERS[provider]
    if provider == "zhuzher":
        target = zhuzher_target(settings)
        if not all(target) or settings["zhuzher"].get("confirmed_target") != target:
            return False
    if spec["scripts"] is not None and not spec["scripts"]:
        return False
    # 与改造前一致：未显式配置 enabled 时，只有默认平台视为启用
    return (settings.get(spec["config_key"]) or {}).get("enabled", provider == DEFAULT_PROVIDER)


def task_unavailable_reason(name: str, platform: str, settings: dict[str, Any]) -> str:
    if task_is_available(name, platform, settings):
        return ""
    if name == "pms_fetch":
        spec = PMS_PROVIDERS[active_pms_provider(settings)]
        label = spec["label"]
        if spec["platform"] == "zhuzher" and settings.get("zhuzher", {}).get("enabled"):
            return "请登录住哲云，核对门店、酒店 ID 和目标数据库后保存配置"
        if spec["scripts"] is not None and not spec["scripts"] and (settings.get(spec["config_key"]) or {}).get("enabled"):
            return f"{label}报表采集尚未接入，当前仅支持登录验证"
    else:
        label = {"meituan": "美团", "ctrip": "携程"}.get(platform, platform)
    return f"{label}采集已禁用，请先在配置页启用"


def task_specs(name: str, settings: dict[str, Any]) -> list[tuple[str, str, list[str]]] | None:
    """返回 None 表示不是 PMS 任务，交由调用方走原有注册表。"""
    if name != "pms_fetch":
        return None
    spec = PMS_PROVIDERS[active_pms_provider(settings)]
    if spec["scripts"] is not None:
        scripts = spec["scripts"]
        if active_pms_provider(settings) == "foxhis":
            foxhis = settings.get("foxhis") or {}
            reports = load_foxhis_accounts().effective_reports(foxhis)
            if reports:
                selected = reports.split(",") if isinstance(reports, str) else reports
                names = {f"foxhis_{item.strip()}_data.py" for item in selected}
                scripts = [item for item in scripts if item[1] in names]
                if not scripts:
                    raise ValueError("西软未选择有效的采集报表")
        return [(platform, script, list(args)) for platform, script, args in scripts]
    return [(spec["platform"], spec["entry_script"], list(spec["entry_args"]))]


def script_path(settings: dict[str, Any], platform: str, filename: str) -> Path | None:
    """返回 None 表示不是 PMS 平台，交由调用方走原有解析。"""
    for spec in PMS_PROVIDERS.values():
        if spec["platform"] != platform:
            continue
        section = settings.get(spec["config_key"]) or {}
        code_dir = (byh_path(section.get("code_dir")) if platform == "pms"
                    else project_path(section.get("code_dir"), spec["default_code_dir"]))
        entry = section.get("entry_script") or spec["entry_script"] or filename
        if spec["config_key"] == "foxhis" and _foxhis_multi_report_scripts(section):
            entry = filename
        return code_dir / entry
    return None


def _foxhis_multi_report_scripts(foxhis: dict[str, Any]) -> bool:
    """多个业务库不使用自定义入口，避免旧脚本只采集第一个库。"""
    if not isinstance(foxhis.get("accounts"), list):
        return False
    return len(load_foxhis_accounts().complete_accounts(foxhis)) >= 2


def task_timeout(settings: dict[str, Any], platform: str) -> int | None:
    for spec in PMS_PROVIDERS.values():
        if spec["platform"] != platform:
            continue
        section = settings.get(spec["config_key"]) or {}
        timeout = int(section.get("timeout_seconds") or spec["timeout_seconds"])
        accounts = section.get("accounts")
        if spec["config_key"] == "foxhis" and isinstance(accounts, list):
            for account in accounts:
                if not isinstance(account, dict):
                    continue
                raw = account.get("timeout_seconds")
                if raw in (None, ""):
                    continue
                try:
                    timeout = max(timeout, int(raw))
                except (TypeError, ValueError):
                    continue
        return timeout
    return None


def pms_platforms() -> set[str]:
    return {spec["platform"] for spec in PMS_PROVIDERS.values()}


def pms_env_prefixes() -> dict[str, str]:
    """平台 → 环境变量前缀，供 runner.build_env 批量注入。"""
    return {spec["platform"]: spec["config_key"].upper() for spec in PMS_PROVIDERS.values()}


# ---------------------------------------------------------------------------
# 面板侧
# ---------------------------------------------------------------------------


def provider_options() -> list[dict[str, str]]:
    return [
        {"value": key, "label": spec["label"], "card": spec["card_key"]}
        for key, spec in PMS_PROVIDERS.items()
    ]


def card_keys() -> list[str]:
    return [spec["card_key"] for spec in PMS_PROVIDERS.values()]


def apply_provider_selection(settings: dict[str, Any], provider: str) -> bool:
    """选中某个平台时，同步各平台的 enabled 开关。返回是否被接受。"""
    if provider not in PMS_PROVIDERS:
        return False
    settings.setdefault("pms", {})["provider"] = provider
    kept = enabled_provider_keys(provider)
    for key, spec in PMS_PROVIDERS.items():
        settings.setdefault(spec["config_key"], {})["enabled"] = key in kept
    return True
