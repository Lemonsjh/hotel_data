from __future__ import annotations

import hashlib
import json
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pymysql
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from OTA采集服务.pms_history_retention import cleanup_rows

URL = os.environ.get("BYPMS_CONTRACT_URL", "https://pms-api.bypms.cn/core/api/v1/contract/get")
COOKIE = os.environ.get("BYPMS_COOKIE", "").strip()
HOTEL_ID = os.environ.get("HOTEL_ID", "").strip()
HOTEL_NAME = os.environ.get("BYPMS_HOTEL_NAME", "").strip()
TIMEOUT = int(os.environ.get("BYPMS_TIMEOUT_SECONDS", "30"))
SOURCE = "PMS（宝寓）"
TABLE = "jd01_booking_detail"

def arrival_window(today: date, initial: bool) -> tuple[date, date]:
    return (today - timedelta(days=29) if initial else today), today + timedelta(days=30)


def initial_marker() -> Path:
    db = mysql_config()
    key = json.dumps([db["host"], db["port"], db["database"], HOTEL_ID])
    output = Path(os.environ.get("HOTEL_OTA_OUTPUT_DIR") or Path(__file__).resolve().parents[1] / "OTA数据")
    return output / "bypms" / f"jd01_arrival_{hashlib.sha256(key.encode()).hexdigest()}.done"


def mysql_config() -> dict[str, Any]:
    return {
        "host": os.environ.get("MYSQL_HOST") or os.environ.get("HOTEL_OTA_MYSQL_HOST", "127.0.0.1"),
        "port": int(os.environ.get("MYSQL_PORT") or os.environ.get("HOTEL_OTA_MYSQL_PORT", "3306")),
        "user": os.environ.get("MYSQL_USER") or os.environ.get("HOTEL_OTA_MYSQL_USER", ""),
        "password": os.environ.get("MYSQL_PASSWORD") or os.environ.get("HOTEL_OTA_MYSQL_PASSWORD", ""),
        "database": os.environ.get("MYSQL_DATABASE") or os.environ.get("HOTEL_OTA_MYSQL_DATABASE", ""),
        "charset": "utf8mb4",
    }


def parse_datetime(value: Any) -> datetime | None:
    text = str(value or "").strip()
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            pass
    return None


def decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value)) if value not in (None, "") else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def fetch_contracts(session: requests.Session, cutoff: date) -> tuple[list[dict], list[dict]]:
    contracts: list[dict] = []
    nights: list[dict] = []
    total = None
    for page in range(1, 501):
        response = session.post(
            URL,
            json={"contractState": "D", "checkIn": cutoff.isoformat(),
                  "_pidx": page, "_pageSize": 20},
            headers={"Accept": "application/json", "Cookie": COOKIE,
                     "Referer": "https://www.bypms.cn/console/contract/", "User-Agent": "Mozilla/5.0"},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(payload, dict) or payload.get("state") != 0 or not isinstance(data, dict):
            raise RuntimeError(f"ByPMS contract API failed on page {page}")
        batch, batch_nights, page_info = data.get("contracts"), data.get("nights"), data.get("_page")
        if not isinstance(batch, list) or not isinstance(batch_nights, list) or not isinstance(page_info, dict):
            raise RuntimeError(f"ByPMS contract API returned incomplete page {page}")
        empty = page_info.get("total") == 0 and not batch and not batch_nights
        if not empty and (page_info.get("pageIndex") != page or not isinstance(page_info.get("total"), int)):
            raise RuntimeError(f"ByPMS contract API returned wrong pagination on page {page}")
        if total is None:
            total = page_info["total"]
        elif total != page_info["total"]:
            raise RuntimeError("ByPMS contract result changed during pagination")
        contracts.extend(item for item in batch if isinstance(item, dict))
        nights.extend(item for item in batch_nights if isinstance(item, dict))
        if len(contracts) > total:
            raise RuntimeError("ByPMS contract API returned more orders than reported")
        if len(contracts) == total:
            return contracts, nights
        if not batch:
            raise RuntimeError("ByPMS contract API ended before total was reached")
    raise RuntimeError("ByPMS contract API exceeded 500 pages")


def room_count(nights: list[dict]) -> int | None:
    if not nights:
        return None
    events: list[tuple[datetime, int]] = []
    for night in nights:
        start, end = parse_datetime(night.get("checkIn")), parse_datetime(night.get("checkOut"))
        if start is None or end is None or start >= end:
            return None
        events.extend(((start, 1), (end, -1)))
    concurrent = highest = 0
    for _, change in sorted(events):
        concurrent += change
        highest = max(highest, concurrent)
    return highest


def transform(contracts: list[dict], nights: list[dict], window: tuple[date, date],
              snapshot: datetime) -> list[dict[str, Any]]:
    start, end = window
    by_contract: dict[str, list[dict]] = defaultdict(list)
    for night in nights:
        by_contract[str(night.get("contractId"))].append(night)
    rows = []
    seen: set[str] = set()
    for contract in contracts:
        order_id = str(contract.get("id") or "").strip()
        arrival = parse_datetime(contract.get("checkIn"))
        departure = parse_datetime(contract.get("checkOut"))
        if not order_id or not arrival or not departure or departure.date() < start:
            raise RuntimeError("ByPMS contract lacks order ID or expected checkout date")
        if order_id in seen:
            raise RuntimeError("ByPMS contract API returned duplicate order IDs")
        seen.add(order_id)
        if not start <= arrival.date() <= end:
            continue
        related = by_contract[order_id]
        names = {str(item.get("roomTypeName") or "").strip() for item in related}
        names.discard("")
        fee = decimal(contract.get("priceFang"))
        nights_count = decimal(contract.get("amount"))
        nightly_price = (fee / nights_count).quantize(Decimal("0.01")) if fee is not None and nights_count and nights_count > 0 else None
        state = str(contract.get("state") or "").strip()
        rows.append({
            "hotel_name": HOTEL_NAME, "hotel_id": HOTEL_ID, "source_platform": SOURCE,
            "order_id": order_id, "booking_time": parse_datetime(contract.get("createTime")),
            "contact": contract.get("infoRealname") or None,
            "guest_source": contract.get("channelChs") or contract.get("channel") or None,
            "member_level": contract.get("channelAccountName") or None,
            "arrival_time": arrival, "departure_time": departure,
            "room_type_name": next(iter(names)) if len(names) == 1 else None,
            "room_count": room_count(related), "price_type": contract.get("contractType") or None,
            "room_price": nightly_price, "prepayment": None, "guarantee_method": None,
            "booking_status": {"D": "正常单", "P": "预订", "E": "已离店"}.get(state, f"未知({state})"),
            "hold_time": None, "remarks": contract.get("infoRemark") or None,
            "operator_name": contract.get("emplName") or None, "snapshot_time": snapshot,
        })
    return rows


def sync_mysql(rows: list[dict[str, Any]], window: tuple[date, date]) -> None:
    start, end = window
    columns = tuple(rows[0]) if rows else (
        "hotel_name", "hotel_id", "source_platform", "order_id", "booking_time", "contact",
        "guest_source", "member_level", "arrival_time", "departure_time", "room_type_name",
        "room_count", "price_type", "room_price", "prepayment", "guarantee_method",
        "booking_status", "hold_time", "remarks", "operator_name", "snapshot_time",
    )
    sql = f"INSERT INTO `{TABLE}` ({', '.join(columns)}) VALUES ({', '.join(f'%({name})s' for name in columns)})"
    connection = pymysql.connect(**mysql_config())
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"DELETE FROM `{TABLE}` WHERE hotel_id=%s AND source_platform=%s "
                "AND arrival_time >= %s AND arrival_time < %s",
                (HOTEL_ID, SOURCE, start, end + timedelta(days=1)),
            )
            if rows:
                cursor.executemany(sql, rows)
                cleanup_rows(cursor, TABLE, rows, HOTEL_ID, SOURCE)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def main() -> int:
    if not COOKIE or not HOTEL_ID:
        raise RuntimeError("BYPMS_COOKIE or HOTEL_ID is empty")
    snapshot = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
    marker = initial_marker()
    initial = not marker.is_file()
    window = arrival_window(snapshot.date(), initial)
    with requests.Session() as session:
        # checkIn 是入住日期下限；窗口结束日期在转换时过滤。
        contracts, nights = fetch_contracts(session, window[0])
    rows = transform(contracts, nights, window, snapshot)
    sync_mysql(rows, window)
    if initial:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    print(f"ByPMS JD01 synced: checkin={window[0]}..{window[1]} rows={len(rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
