"""Keep confirmed OTA login alerts across collection runs and panel refreshes."""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import runner


SCOPES = {
    "meituan": ("meituan", ("me_cookie", "eb_cookie")),
    "meituan_promotion": ("meituan", ("me_cookie", "eb_cookie", "promotion_cookie")),
    "ctrip": ("ctrip", ("cookie",)),
}
COOLDOWN_SKIP_MARKERS = {
    "meituan_promotion_performance": "promotion performance skipped:",
    "meituan_video_upload_status": "video upload status skipped:",
    "meituan_promotion_status": "promotion status skipped:",
}
AUTH_REQUIRED = re.compile(
    r"^(?:RuntimeError: )?OTA_AUTH_REQUIRED\[(meituan|meituan_promotion|ctrip)\]: ?", re.MULTILINE,
)
BEIJING = timezone(timedelta(hours=8))


def state_path() -> Path:
    return runner.CONFIG_PATH.parent.parent / "state" / "ota_login_alerts.json"


def _load_state() -> dict:
    try:
        state = runner.load_json(state_path(), {})
    except (OSError, ValueError):
        return {}
    if not isinstance(state, dict):
        return {}
    return {scope: entry for scope, entry in state.items() if scope in SCOPES and _valid_entry(entry)}


def _valid_entry(entry) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get("verified_at"), int):
        return False
    failures = entry.get("failures")
    return isinstance(failures, dict) and all(
        isinstance(item, dict) and isinstance(item.get("started"), int)
        and isinstance(item.get("detected_at"), str)
        for item in failures.values()
    )


def _hotel(settings: dict, platform: str) -> list[str]:
    return [runner.internal_hotel_id(settings, platform), str((settings.get("mysql") or {}).get("database") or "")]


def _cred_hash(settings: dict, scope: str) -> str:
    platform, credentials = SCOPES[scope]
    section = settings.get(platform) or {}
    payload = [str(section.get(key) or "") for key in credentials]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()


def load_alerts(settings: dict) -> dict[str, str]:
    alerts = {}
    for scope, record in _load_state().items():
        platform, _ = SCOPES[scope]
        if not (settings.get(platform) or {}).get("enabled", True) or record.get("hotel") != _hotel(settings, platform):
            continue
        stored_hash = record.get("cred_hash")
        if stored_hash and stored_hash != _cred_hash(settings, scope):
            continue
        failures = record.get("failures") or {}
        if failures:
            alerts[scope] = max(failure["detected_at"] for failure in failures.values())
    return alerts


def _record(settings: dict, scopes: set[str], started: int, task: str, expired: bool) -> None:
    if not scopes:
        return
    detected_at = datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
    path = state_path()
    try:
        with runner.config_transaction.transaction(runner.CONFIG_PATH):
            configured = runner.require_valid_settings(runner.load_json(runner.CONFIG_PATH, {}), runner.CONFIG_PATH)
            state = _load_state()
            changed = False
            for scope in scopes:
                platform, credentials = SCOPES[scope]
                hotel = _hotel(settings, platform)
                previous, current = settings.get(platform) or {}, configured.get(platform) or {}
                if hotel != _hotel(configured, platform) or any(previous.get(key) != current.get(key) for key in credentials):
                    continue
                cred_hash = _cred_hash(configured, scope)
                entry = state.get(scope, {})
                if entry.get("hotel") != hotel or (entry.get("cred_hash") and entry.get("cred_hash") != cred_hash):
                    entry = {"hotel": hotel, "cred_hash": cred_hash, "verified_at": 0, "failures": {}}
                else:
                    entry["cred_hash"] = cred_hash
                if started <= entry.get("verified_at", 0):
                    continue
                failures = entry.setdefault("failures", {})
                if not task:
                    entry["verified_at"] = started
                    entry["failures"] = {key: value for key, value in failures.items() if value["started"] > started}
                elif expired and started >= failures.get(task, {}).get("started", 0):
                    failures[task] = {"started": started, "detected_at": detected_at}
                elif not expired and task in failures and started >= failures[task]["started"]:
                    del failures[task]
                else:
                    continue
                state[scope] = entry
                changed = True
            if changed:
                runner.save_json(path, state)
    except (OSError, ValueError):
        print("警告：无法更新本地 OTA 登录告警", flush=True)


def record_task_result(settings: dict, platform: str, task: str, return_code: int, output: str, started: int) -> None:
    scopes = {scope for scope, (owner, _) in SCOPES.items() if owner == platform}
    if return_code:
        scopes.intersection_update(AUTH_REQUIRED.findall(output))
    else:
        skip_marker = COOLDOWN_SKIP_MARKERS.get(task)
        if skip_marker and skip_marker in output:
            return
        state = _load_state()
        scopes = {scope for scope in scopes if task in state.get(scope, {}).get("failures", {})}
    _record(settings, scopes, started, task, expired=bool(return_code))


def record_verified_login(settings: dict, scope: str) -> None:
    if scope in SCOPES:
        _record(settings, {scope}, time.time_ns(), task="", expired=False)


def public_error(message: str) -> str:
    return AUTH_REQUIRED.sub("", message)
