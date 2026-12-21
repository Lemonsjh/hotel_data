"""去呼呼 JD02 离店客单明细：按昨日离店筛选客单并读取同住人列表，逐客保存。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from itertools import count
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from OTA采集服务.pms_guest_storage import sync_guest_details
from quhuhu_pms.common import MAPPING_PLATFORM, SOURCE, batch, check, dec, night_audit_date, now_shanghai, order_id_of, parse_dt, quhuhu_session, run, to_int

PAGE_SIZE = 50


def build_guest_rows(item: dict, detail: dict, day: date, base: dict) -> list[dict]:
    stay = (detail or {}).get("stayInfo") if isinstance(detail, dict) else None
    check(isinstance(stay, dict), f"去呼呼 JD02 客单 {item.get('stayNo')} 缺少详情 stayInfo")
    stay_no = str(stay.get("stayNo") or item.get("stayNo") or "").strip()
    order_id = order_id_of(stay, item, fallback=stay_no)
    arrival = parse_dt(stay.get("realInTime")) or parse_dt(item.get("realCheckInTime")) or parse_dt(stay.get("checkInTime"))
    departure = parse_dt(stay.get("realOutTime")) or parse_dt(item.get("realCheckOutTime")) or parse_dt(stay.get("checkOutTime"))
    check(bool(stay_no) and arrival is not None and departure is not None, f"去呼呼 JD02 客单 {stay_no} 缺少抵离时间")
    if departure.date() != day:
        return []

    raw_price = stay.get("realPrice") if stay.get("realPrice") is not None else item.get("realPrice")
    price = dec(raw_price, f"JD02({stay_no}).realPrice", quant="0.01") if raw_price not in (None, "") else None
    common_fields = {
        **base, "business_date": day, "order_id": order_id or None, "main_checkin_id": stay_no,
        "room_number": str(stay.get("doorNo") or item.get("doorNo") or "").strip() or None,
        "room_type_name": str(stay.get("roomTypeName") or item.get("roomTypeName") or "").strip() or None,
        "room_type_id": None, "room_price": price, "arrival_time": arrival, "departure_time": departure,
        "checkin_type": "钟点房" if item.get("hourOrder") else "全日房",
        "order_source": str(stay.get("orderSource") or item.get("orderSource") or "").strip() or None,
        "guest_source": str(stay.get("channelName") or item.get("channelName") or "").strip() or None,
        "member_level": str(stay.get("memberCardType") or item.get("memberCardType") or "").strip() or None,
        "price_stakeholder_name": str(stay.get("contact") or item.get("contact") or "").strip() or None,
        "price_stakeholder_mobile": str(stay.get("contactTel") or item.get("contactTel") or "").strip() or None,
        "order_memo": str(stay.get("remark") or item.get("remark") or "").strip() or None,
        "checkin_status": str(item.get("statusName") or "离店").strip(),
    }

    main_id = stay.get("mainGstId")
    guests = [g for g in ((detail or {}).get("stayGuestInfoList") or [])
              if isinstance(g, dict) and str(g.get("isDel") or "0") != "1"]
    if not guests:
        return [{
            **common_fields,
            "customer_id": str(main_id) if main_id else None,
            "customer_name": str(stay.get("mainGstName") or item.get("mainGstName") or item.get("name") or "").strip() or None,
            "id_card_number": None,
            "customer_mobile": str(item.get("mainGstMobile") or stay.get("contactTel") or "").strip() or None,
            "main_checkin_person": 1,
        }]

    rows, seen_ids = [], set()
    for g in guests:
        gid = str(g.get("id") or "").strip()
        if gid and gid in seen_ids:
            continue
        if gid:
            seen_ids.add(gid)
        is_main = 1 if (main_id and str(main_id) == gid) or (not main_id and not rows) else 0
        mobile = str(g.get("mobile") or (stay.get("contactTel") if is_main else "") or "").strip() or None
        rows.append({
            **common_fields,
            "customer_id": gid or None,
            "customer_name": str(g.get("gstName") or "").strip() or None,
            "id_card_number": str(g.get("credNo") or "").strip() or None,
            "customer_mobile": mobile,
            "main_checkin_person": is_main,
        })
    return rows


def collect(hotel_id, username, password, configured_name, snapshot: datetime, clock=now_shanghai) -> list[dict] | None:
    day = snapshot.date() - timedelta(days=1)
    d_str = day.isoformat()
    rows, seen_stays = [], set()
    with quhuhu_session(username, password, configured_name) as (hotel_name, api):
        if night_audit_date(api) <= day:
            return None
        base = batch(hotel_id, hotel_name, snapshot)
        fetched, expected = 0, None
        for page in count(1):
            check(page <= 200, "去呼呼 JD02 离店客单分页过多")
            data = api(
                "POST", "/api/guestOrderList/queryList.do",
                data={"pageSize": PAGE_SIZE, "pageNum": page, "queryType": 0, "queryOrder": "orderStatus",
                      "orderStatus": 8, "searchDateType": "CheckOutDate", "startDate": d_str, "endDate": d_str},
                label=f"JD02({d_str} p{page})",
            )
            total = to_int((data or {}).get("rowCount", 0), "JD02.rowCount")
            check(expected is None or expected == total, "去呼呼 JD02 翻页期间总数发生变化")
            expected = total
            items = (data or {}).get("orderInfoList") or []
            if total == 0:
                break
            check(bool(items), "去呼呼 JD02 分页不完整")
            for item in items:
                sno = str(item.get("stayNo") or "").strip()
                check(bool(sno), "去呼呼 JD02 缺少客单号 stayNo")
                if sno in seen_stays:
                    continue
                seen_stays.add(sno)
                detail = api("GET", "/api/order/queryDetail.do", params={"stayNo": sno}, label=f"客单详情({sno})")
                rows.extend(build_guest_rows(item, detail, day, base))
            fetched += len(items)
            if fetched >= total:
                break
    check(clock().date() == snapshot.date(), "去呼呼 JD02 采集跨过日期边界，本轮不写入")
    return rows


def execute(hotel_id, username, password, configured_name, snapshot, dry):
    rows = collect(hotel_id, username, password, configured_name, snapshot)
    if rows is None:
        return None
    if not dry:
        sync_guest_details(rows, hotel_id, snapshot, SOURCE, MAPPING_PLATFORM)
    day = snapshot.date() - timedelta(days=1)
    return f"{day}，{len({r['main_checkin_id'] for r in rows})} 间离店客单，{len(rows)} 位登记客人"


def main(argv=None) -> int:
    return run("jd02", argv, execute)


if __name__ == "__main__":
    raise SystemExit(main())
