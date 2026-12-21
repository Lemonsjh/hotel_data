"""去呼呼 RS01 房费明细：消费明细报表（accountType=1 房费科目）关联客单信息并逐日与 JY01 对账。"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import count
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.daily_storage import collection_dates
from bdx_pms.room_revenue_storage import ROW_KEY, has_history, sync_mysql
from quhuhu_pms.common import MAPPING_PLATFORM, SOURCE, batch, check, dec, night_audit_date, now_shanghai, order_id_of, parse_date, parse_dt, quhuhu_session, run, to_int
from quhuhu_pms.daily_report import parse_comprehensive_by_date

NIGHT_BY_CODE = {"1001": Decimal("1.00"), "1002": Decimal("0.50"), "1003": Decimal("1.00")}
ZERO = Decimal("0.00")


def room_fee_codes(debit_payload) -> set[str]:
    items = (debit_payload or {}).get("accountInfoList") if isinstance(debit_payload, dict) else None
    codes = {str(x.get("accountCode") or "").strip() for x in (items or []) if isinstance(x, dict) and x.get("accountType") == 1}
    check(bool(codes), "去呼呼 RS01 未获取到房费消费科目")
    return codes


def _fetch_stay_index(api, start: date, end: date, needed: set[str]) -> dict[str, dict]:
    index: dict[str, dict] = {}
    if not needed:
        return index
    q_start = (start - timedelta(days=7)).isoformat()
    q_end = (end + timedelta(days=1)).isoformat()
    fetched, expected = 0, None
    for page in count(1):
        check(page <= 200, "去呼呼 RS01 关联客单分页过多")
        data = api(
            "POST", "/api/guestOrderList/queryList.do",
            data={"pageSize": 50, "pageNum": page, "queryType": 0, "queryOrder": "orderStatus",
                  "searchDateType": "CheckInDate", "startDate": q_start, "endDate": q_end},
            label=f"RS01客单关联(p{page})",
        )
        total = to_int((data or {}).get("rowCount", 0), "RS01客单.rowCount")
        check(expected is None or expected == total, "去呼呼 RS01 关联客单翻页期间总数变化")
        expected = total
        items = (data or {}).get("orderInfoList") or []
        if total == 0 or not items:
            break
        for item in items:
            sno = str(item.get("stayNo") or "").strip()
            if sno:
                index[sno] = item
        fetched += len(items)
        if fetched >= total:
            break
    for sno in sorted(needed - index.keys()):
        od = (api("GET", "/api/order/queryDetail.do", params={"stayNo": sno}, label=f"客单详情({sno})") or {}).get("stayInfo")
        if isinstance(od, dict):
            index[sno] = od
    return index


def build_revenue_rows(
    accounts_payload,
    fee_codes: set[str],
    stay_index: dict[str, dict],
    jy01_by_day: dict[date, dict],
    dates: list[date],
    *,
    hotel_id: str,
    hotel_name: str,
    snapshot: datetime,
) -> list[dict]:
    groups = (accounts_payload or {}).get("accountsList") if isinstance(accounts_payload, dict) else None
    check(isinstance(groups, list), "去呼呼 RS01 消费明细返回格式无效")
    day_set = set(dates)
    base = batch(hotel_id, hotel_name, snapshot)
    raw_rows: list[tuple[dict, str, str]] = []
    fee_by_day: dict[date, Decimal] = defaultdict(lambda: ZERO)
    nights_by_day: dict[date, Decimal] = defaultdict(lambda: ZERO)

    for grp in groups:
        for item in (grp.get("transferList") or []):
            code = str(item.get("accountsCode") or "").strip()
            if code not in fee_codes:
                continue
            day = parse_date(item.get("createDate"))
            check(day in day_set, f"去呼呼 RS01 返回查询范围外的营业日 {item.get('createDate')!r}")
            room_no = str(item.get("doorNo") or "").strip()
            subject = str(item.get("accountsItemName") or grp.get("accountsName") or "").strip()
            check(bool(room_no) and bool(subject), f"去呼呼 RS01 {day} 缺少房号或收费科目")
            fee = dec(item.get("money"), f"RS01({day}.{room_no}).money", quant="0.01")
            sno = str(item.get("stayNo") or "").strip()
            stay = stay_index.get(sno) or {}
            order_id = order_id_of(stay, fallback=sno)
            nights = NIGHT_BY_CODE.get(code, ZERO) if fee >= 0 else ZERO
            is_hour = code == "1004" or bool(stay.get("hourOrder")) or bool(stay.get("hourRoom"))
            stay_type = "钟点房" if is_hour else ("过夜" if code in NIGHT_BY_CODE else None)
            raw_price = stay.get("realPrice")
            daily_price = dec(raw_price, f"RS01({sno}).realPrice", quant="0.01") if raw_price not in (None, "") else None
            row = {
                **base, "business_date": day, "room_no": room_no,
                "room_type_name": str(stay.get("roomTypeName") or "").strip() or None,
                "room_type_id": None,
                "guest_name": str(item.get("guestName") or stay.get("mainGstName") or "").strip() or None,
                "customer_source": str(item.get("channelName") or stay.get("channelName") or "").strip() or None,
                "checkin_time": parse_dt(stay.get("realCheckInTime")) or parse_dt(stay.get("realInTime")) or parse_dt(stay.get("checkInTime")),
                "checkout_time": parse_dt(stay.get("realCheckOutTime")) or parse_dt(stay.get("realOutTime")) or parse_dt(stay.get("checkOutTime")),
                "rack_rate": None,
                "price_type": str(stay.get("bookingTypeName") or "").strip() or None,
                "room_daily_price": daily_price,
                "stay_type": stay_type,
                "charge_subject": subject,
                "room_nights": nights,
                "room_fee": fee,
                "operator_name": str(item.get("creatorName") or item.get("modifierName") or "").strip() or None,
                "order_id": order_id,
                "source_payment_id": "",
                "channel_unit_id": None,
            }
            raw_rows.append((row, sno, str(item.get("createTime") or "")))
            fee_by_day[day] += fee
            nights_by_day[day] += nights

    for day in dates:
        exp_fee, exp_rn = jy01_by_day[day]["room_revenue"], jy01_by_day[day]["room_nights"]
        check(fee_by_day[day] == exp_fee, f"去呼呼 RS01 {day} 房费与 JY01 不符：流水 {fee_by_day[day]:.2f}，日报 {exp_fee:.2f}")
        check(nights_by_day[day] == exp_rn, f"去呼呼 RS01 {day} 间夜与 JY01 不符：流水 {nights_by_day[day]}，日报 {exp_rn}")

    # 同 (order_id, business_date, room_no, charge_subject) 存在多条冲调流水时用 source_payment_id 区分
    buckets: dict[tuple, list[tuple[dict, str, str]]] = defaultdict(list)
    for entry in raw_rows:
        r = entry[0]
        buckets[(r["order_id"], r["business_date"], r["room_no"], r["charge_subject"])].append(entry)
    rows: list[dict] = []
    for entries in buckets.values():
        if len(entries) == 1:
            rows.append(entries[0][0])
        else:
            for idx, (r, sno, _ctime) in enumerate(sorted(entries, key=lambda x: (x[2], x[0]["room_fee"])), 1):
                r["source_payment_id"] = f"{sno or 'row'}#{idx}"
                rows.append(r)
    check(len({tuple(r[k] for k in ROW_KEY) for r in rows}) == len(rows), "去呼呼 RS01 唯一键重复")
    return rows


def collect(hotel_id, username, password, configured_name, *, initialized: bool, snapshot: datetime, clock=now_shanghai):
    dates = collection_dates(snapshot.date(), initialized)
    first, last = dates[0].isoformat(), dates[-1].isoformat()
    with quhuhu_session(username, password, configured_name) as (hotel_name, api):
        if night_audit_date(api) <= dates[-1]:
            return None
        fee_codes = room_fee_codes(api("GET", "/api/accountInfo/queryDebitList.do", params={}, label="消费科目"))
        jy01_raw = api("GET", "/api/report/queryComprehensiveByDate.do", params={"startDate": first, "endDate": last}, label="JY01对账")
        acc_raw = api("GET", "/api/report/queryAccountsDetail.do", params={"startTime": first, "endTime": last, "debit": 1}, label="消费明细报表")
        jy01_rows = parse_comprehensive_by_date(jy01_raw, dates, hotel_id=hotel_id, hotel_name=hotel_name, snapshot=snapshot)
        needed = {
            str(x.get("stayNo") or "").strip()
            for g in (acc_raw or {}).get("accountsList") or []
            for x in (g.get("transferList") or [])
            if str(x.get("accountsCode") or "").strip() in fee_codes and str(x.get("stayNo") or "").strip()
        }
        stay_index = _fetch_stay_index(api, dates[0], dates[-1], needed)
    check(clock().date() == snapshot.date(), "去呼呼 RS01 采集跨过日期边界，本轮不写入")
    return build_revenue_rows(
        acc_raw, fee_codes, stay_index, {r["business_date"]: r for r in jy01_rows}, dates,
        hotel_id=hotel_id, hotel_name=hotel_name, snapshot=snapshot,
    )


def execute(hotel_id, username, password, configured_name, snapshot, dry, *, initialized: bool):
    rows = collect(hotel_id, username, password, configured_name, initialized=initialized, snapshot=snapshot)
    if rows is None:
        return None
    if not dry:
        sync_mysql(rows, hotel_id, snapshot, initialized=initialized, source=SOURCE, mapping_platform=MAPPING_PLATFORM)
    dates = collection_dates(snapshot.date(), initialized)
    return (f"{dates[0]} 至 {dates[-1]}（{len(dates)} 天），{len(rows)} 条流水，"
            f"间夜 {sum(r['room_nights'] for r in rows)}，房费 {sum(r['room_fee'] for r in rows):.2f} 元")


def main(argv=None) -> int:
    return run("rs01", argv, execute, history=has_history)


if __name__ == "__main__":
    raise SystemExit(main())
