"""北斗星 JD02 昨日实际离店明细，逐客保存 60 天。"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.booking_report import text
from bdx_pms.collector import now_shanghai
from bdx_pms.room_analysis import business_day, number
from bdx_pms.storage import SOURCE
from OTA采集服务.bdx_login import BASE_URL, authenticate
from OTA采集服务.pms_guest_storage import sync_guest_details


REPORT_PAGE = BASE_URL + "/Report/CheckInfoInAndOutDetails_10020?reportId=10020"
REPORT_API = BASE_URL + "/Report/GetCheckInfoInAndOutDetails"
OTA_SOURCES = {"美团": "美团", "携程": "携程", "飞猪": "飞猪"}


def fetch_departures(session, day):
    query = {"Type": "3", "LiveShow": "1", "Date": day.isoformat(), "DateTo": day.isoformat(),
             "RoomNo": "", "BookNo": "", "StaffNo": "", "CustomerType": "", "PriceCodeId": ""}
    try:
        response = session.post(REPORT_API, data=query, timeout=20, allow_redirects=False,
                                headers={"Referer": REPORT_PAGE, "X-Requested-With": "XMLHttpRequest"})
        if response.status_code != 200:
            raise RuntimeError(f"北斗星 JD02 {day} 请求返回 HTTP {response.status_code}")
        return response.json()
    except requests.RequestException:
        raise RuntimeError(f"北斗星 JD02 {day} 未返回有效的离店明细") from None


def transform(items, day, snapshot, hotel_id, hotel_name):
    if not isinstance(items, list):
        raise ValueError(f"北斗星 JD02 {day} 离店明细响应无效")
    rows = []
    for item in items:
        if not isinstance(item, dict) or item.get("StatusName") != "离店":
            raise ValueError(f"北斗星 JD02 {day} 离店状态或记录无效")
        try:
            arrival, departure = (datetime.strptime(item[key], "%m/%d/%Y %H:%M:%S")
                                  for key in ("CheckInDateTime", "CheckOutDateTime"))
            # 夜审前跨午夜退房时，离店营业日和实际离店时间的自然日可能不同。
            checkout_day = departure.date()
            if "CheckOutDate" in item:
                checkout_day = datetime.strptime(item["CheckOutDate"], "%m/%d/%Y %H:%M:%S").date()
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"北斗星 JD02 {day} 入住时间、离店营业日或离店时间无效") from None
        if checkout_day != day or departure.date() < day or not arrival <= departure <= snapshot:
            raise ValueError(f"北斗星 JD02 {day} 实际离店日期或时间不符")
        price = text(item.get("Price"))
        order_id = text(item.get("BookNo"))
        rows.append({
            "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE, "business_date": day,
            "order_id": order_id if order_id != "0" else None, "room_number": text(item.get("RoomNo")),
            "room_type_name": text(item.get("RoomType")), "customer_name": text(item.get("Name")),
            "room_price": number(price, "房价", f"北斗星 JD02 {day}") if price else None,
            "arrival_time": arrival, "departure_time": departure, "order_source": text(item.get("Channel")),
            "guest_source": OTA_SOURCES.get(text(item.get("CompanyName"))), "checkin_status": "已退房",
            "operator_name": text(item.get("CreateStaffName")), "snapshot_time": snapshot,
        })
    return rows


def collect(hotel_id, hotel_code, username, password, configured_name, *, snapshot, clock=now_shanghai):
    if not (hotel_id and hotel_code and username and password):
        raise ValueError("请配置酒店 ID 及北斗星酒店编号、账号和密码")
    day = snapshot.date() - timedelta(days=1)
    with requests.Session() as session:
        hotel_name = authenticate(session, hotel_code, username, password)
        if not hotel_name or (configured_name and hotel_name != configured_name):
            raise ValueError("北斗星 JD02 登录返回的酒店名称缺失或与配置不符")
        if business_day(session, hotel_code, hotel_name, report="JD02") <= day:
            return None
        rows = transform(fetch_departures(session, day), day, snapshot, hotel_id, hotel_name)
    if clock().date() != snapshot.date():
        raise ValueError("北斗星 JD02 采集跨日，本轮不写入")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只查询校验，不写入数据库")
    args = parser.parse_args(argv)
    hotel_id = os.getenv("HOTEL_ID", "").strip()
    snapshot = now_shanghai().replace(microsecond=0)
    try:
        rows = collect(
            hotel_id, os.getenv("BDX_PMS_HOTEL_CODE", "").strip(), os.getenv("BDX_PMS_USERNAME", "").strip(),
            os.getenv("BDX_PMS_PASSWORD", ""), os.getenv("BDX_PMS_HOTEL_NAME", "").strip(), snapshot=snapshot,
        )
        if rows is None:
            print("SKIP [jd02] 北斗星昨日夜审尚未完成，下轮重试。")
            return 0
        if not args.dry_run:
            sync_guest_details(rows, hotel_id, snapshot, SOURCE, "pms_bdx")
        day = snapshot.date() - timedelta(days=1)
        print(f"北斗星 JD02 {day} {'验证' if args.dry_run else '入库'}完成，共 {len(rows)} 条离店客人记录。")
        return 0
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"北斗星 JD02 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
