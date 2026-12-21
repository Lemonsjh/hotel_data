"""去呼呼 PMS 公共会话、接口调用、夜审门禁与统一命令行入口。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import os
import sys

import requests

from OTA采集服务.quhuhu_login import PMS_BASE_URL, ROOM_STATUS_URL, authenticate

SOURCE = "PMS（去呼呼）"
MAPPING_PLATFORM = "pms_quhuhu"
SHANGHAI = timezone(timedelta(hours=8))
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 Edg/126.0.0.0"
)
HEADERS = {
    "User-Agent": USER_AGENT,
    "Origin": PMS_BASE_URL,
    "Referer": ROOM_STATUS_URL,
    "X-Requested-With": "XMLHttpRequest",
}


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI).replace(tzinfo=None)


def check(valid, message: str) -> None:
    if not valid:
        raise ValueError(message)


def dec(value, label: str, *, quant: str | None = None) -> Decimal:
    text = str("" if value is None else value).strip().removesuffix("%").replace(",", "")
    try:
        num = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"去呼呼字段 {label} 数值无效：{value!r}") from None
    check(num.is_finite(), f"去呼呼字段 {label} 数值无效：{value!r}")
    return num.quantize(Decimal(quant), rounding=ROUND_HALF_UP) if quant else num


def to_int(value, label: str, *, non_negative: bool = True) -> int:
    num = dec(value, label)
    check(num == int(num) and (not non_negative or num >= 0), f"去呼呼字段 {label} 应为{'非负' if non_negative else ''}整数：{value!r}")
    return int(num)


def parse_date(value) -> date | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000 if abs(value) >= 1e11 else value, tz=SHANGHAI).date()
    text = str(value or "").strip()
    if text.isdigit() and len(text) >= 10:
        num = int(text)
        return datetime.fromtimestamp(num / 1000 if len(text) >= 13 else num, tz=SHANGHAI).date()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def parse_dt(value) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000 if abs(value) >= 1e11 else value, tz=SHANGHAI).replace(tzinfo=None)
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    return None


def batch(hotel_id: str, hotel_name: str, snapshot: datetime) -> dict:
    return dict(hotel_id=hotel_id, hotel_name=hotel_name, source_platform=SOURCE, snapshot_time=snapshot)


def order_id_of(*sources, fallback: str = "") -> str:
    """优先取纯渠道单号 channelOrderNo，为空时回退原生 orderNo / fallback。"""
    for key in ("channelOrderNo", "orderNo"):
        for src in sources:
            val = str((src or {}).get(key) or "").strip()
            if val:
                return val
    return str(fallback or "").strip()


def env_credentials() -> tuple[str, str, str, str]:
    return (
        os.getenv("HOTEL_ID", "").strip(),
        os.getenv("QUHUHU_PMS_USERNAME", "").strip(),
        os.getenv("QUHUHU_PMS_PASSWORD", ""),
        os.getenv("QUHUHU_PMS_HOTEL_NAME", "").strip(),
    )


def request_json(session: requests.Session, method: str, path: str, *, params=None, data=None, label: str = ""):
    try:
        resp = session.request(
            method, PMS_BASE_URL + path, params=params, data=data,
            headers=HEADERS, timeout=20, allow_redirects=False,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"去呼呼{label}请求返回 HTTP {resp.status_code}")
        payload = resp.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError(f"去呼呼{label}未返回有效响应，请检查登录和网络状态") from None
    if not isinstance(payload, dict) or str(payload.get("code") or "") != "0000":
        msg = payload.get("msg") if isinstance(payload, dict) else ""
        raise RuntimeError(f"去呼呼{label}返回失败{'（' + msg + '）' if msg else ''}")
    return payload.get("data")


@contextmanager
def quhuhu_session(username: str, password: str, configured_name: str):
    with requests.Session() as session:
        info = authenticate(session, username, password)
        hotel_name = str(info.get("hotel_name") or "").strip()
        hotel_no = str(info.get("hotel_no") or "").strip()
        check(bool(hotel_name), "去呼呼登录未识别到酒店名称，本轮不写入")
        check(not configured_name or hotel_name == configured_name,
              "去呼呼返回的酒店与已保存的酒店名称不同，请在配置页重新登录确认")

        def api(method: str, path: str, *, params=None, data=None, label: str = ""):
            merged = {**({"hotelNo": hotel_no} if hotel_no else {}), **(params or {})} or None
            return request_json(session, method, path, params=merged, data=data, label=label)

        api.hotel_no = hotel_no
        yield hotel_name, api


def night_audit_date(api) -> date:
    payload = api("GET", "/api/nightAudit/query.do", params={}, label="夜审状态")
    raw = str(((payload or {}).get("nightAuditInfo") or {}).get("hotelDate") or "").strip()
    day = parse_date(raw)
    check(day is not None, f"去呼呼夜审状态未返回有效营业日：{raw!r}")
    return day


def run(name: str, argv, execute, *, history=None, clock=now_shanghai) -> int:
    parser = argparse.ArgumentParser(description=f"去呼呼 {name}")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只读验证，不写入数据库")
    if history:
        opt = "--dry-run-latest" if name == "jy03" else "--dry-run-yesterday"
        mode.add_argument(opt, dest="recent", action="store_true", help="只读验证日常更新")
    args = parser.parse_args(argv)
    recent = getattr(args, "recent", False)
    dry = args.dry_run or recent
    stamp = clock() if name == "room_status" else clock().replace(microsecond=0)
    if name not in ("room_status", "jd01") and stamp.hour < 5 and not dry:
        print(f"SKIP [quhuhu_{name}] 去呼呼 {name.upper()} 在北京时间 05:00 后采集，本轮跳过。")
        return 0
    try:
        hotel_id, username, password, configured_name = env_credentials()
        check(hotel_id and username and password, "请配置酒店 ID 及去呼呼账号和密码")
        if history and not dry:
            from ota_mysql_writer import connect_mysql
            with connect_mysql() as conn:
                recent = history(conn, hotel_id, source=SOURCE)
        extra = {"initialized": recent} if history else {}
        summary = execute(hotel_id, username, password, configured_name, stamp, dry, **extra)
        if summary is None:
            print(f"SKIP [quhuhu_{name}] 去呼呼昨日夜审尚未完成，下轮重试。")
        elif summary:
            print(f"去呼呼 {name.upper()} {'验证' if dry else '入库'}完成：{summary}")
        return 0
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"去呼呼 {name.upper()} 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1
