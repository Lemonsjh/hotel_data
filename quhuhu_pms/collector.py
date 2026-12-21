"""去呼呼当天房型预测和小时房态采集与核对。"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from quhuhu_pms.common import SOURCE, batch, check, dec, now_shanghai, parse_date, quhuhu_session, run, to_int
from quhuhu_pms.storage import sync_mysql

Q4 = Decimal("0.0001")
ZERO = Decimal("0.0000")
ACTIVE_ORDER_STATUSES = {1, 4}  # 1=预抵, 4=在住


def rate(amount: Decimal, denom: int) -> Decimal:
    return ZERO if denom <= 0 else (amount / Decimal(denom)).quantize(Q4, rounding=ROUND_HALF_UP)


def build_room_status_rows(
    *, rooms, room_type_counts, orders, stop_uses, hotel_inventories,
    rental_rate, unassigned_entries, stay_date: date, snapshot: datetime,
    hotel_id: str, hotel_name: str,
) -> list[dict]:
    check(hotel_id and hotel_name, "缺少酒店 ID 或去呼呼酒店名称，本轮不写入")
    check(rooms and room_type_counts, "去呼呼房间或可售房型列表为空，本轮不写入")

    room_to_type: dict[str, str] = {}
    total_by_type: Counter[str] = Counter()
    for r in rooms:
        rno, rt, rname = (str(r.get(k) or "").strip() for k in ("roomNo", "roomTypeNo", "roomTypeName"))
        check(rno and rt and rname, "去呼呼房间列表存在缺失房号或房型信息，本轮不写入")
        check(rno not in room_to_type, f"去呼呼房间列表出现重复房号 {rno}，本轮不写入")
        room_to_type[rno] = rt
        total_by_type[rt] += 1

    counts: dict[str, tuple[str, int, int]] = {}
    for item in room_type_counts:
        rt, rname = str(item.get("roomTypeNo") or "").strip(), str(item.get("roomTypeName") or "").strip()
        check(rt and rname and rt not in counts, f"去呼呼可售房型 {rt or rname} 缺失或重复，本轮不写入")
        counts[rt] = (rname, to_int(item.get("canBooking"), f"{rt}.canBooking"),
                      to_int(item.get("overBooking", 0), f"{rt}.overBooking"))
    check(set(total_by_type) <= set(counts), "去呼呼可售房型列表缺少在售房型，本轮不写入")

    if rental_rate is not None:
        rnum = to_int(rental_rate.get("roomNum"), "rentalRateInfo.roomNum")
        check(rnum == sum(total_by_type.values()),
              f"去呼呼总房数不一致（房间列表 {sum(total_by_type.values())} != 实时出租率 {rnum}），本轮不写入")

    day_str = stay_date.isoformat()
    inv = [x for x in hotel_inventories if str(x.get("date") or "").strip() == day_str]
    check(len(inv) == 1, f"去呼呼远期库存接口未返回 {day_str} 当日汇总，本轮不写入")
    inv_avail = to_int(inv[0].get("roomCount"), "hotelInventories.roomCount")
    sum_avail = sum(v[1] for v in counts.values())
    check(inv_avail == sum_avail, f"去呼呼当日可售数不一致（房型合计 {sum_avail} != 远期库存 {inv_avail}），本轮不写入")

    stopped_rooms: set[str] = set()
    for s in stop_uses:
        rno = str(s.get("roomNo") or "").strip()
        if not rno:
            continue
        bd, ed = parse_date(s.get("beginDate")), parse_date(s.get("endDate"))
        check(bd is not None and ed is not None, "去呼呼停用/锁房记录缺少有效日期，本轮不写入")
        active = (bd <= stay_date <= ed) if str(s.get("stopStatus") or "").strip() == "136" else (bd <= stay_date < ed)
        if active:
            check(rno in room_to_type, f"去呼呼停用/锁房记录包含未知房间 {rno}，本轮不写入")
            stopped_rooms.add(rno)
    stop_by_type = Counter(room_to_type[rno] for rno in stopped_rooms)

    occ_by_type: Counter[str] = Counter()
    rev_by_type: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    seen_stays: set[str] = set()
    for o in orders:
        try:
            st = int(o.get("orderStatus"))
        except (TypeError, ValueError):
            continue
        if st not in ACTIVE_ORDER_STATUSES or o.get("hourRoom"):
            continue
        in_d = parse_date(o.get("realInDate")) or parse_date(o.get("checkInTime"))
        out_d = parse_date(o.get("realOutDate")) or parse_date(o.get("checkOutTime"))
        check(in_d is not None and out_d is not None, "去呼呼订单缺少入住/离店日期")
        if not (in_d <= stay_date < out_d):
            continue
        sno = str(o.get("stayNo") or "").strip()
        if sno:
            check(sno not in seen_stays, f"去呼呼订单接口出现重复入住单 {sno}，本轮不写入")
            seen_stays.add(sno)
        rt = str(o.get("roomTypeNo") or "").strip()
        check(rt in counts, f"去呼呼订单包含未知房型 {rt}，本轮不写入")
        price = dec(o.get("realPrice", "0"), f"order({sno}).realPrice")
        check(price >= 0, f"去呼呼订单 {sno} 房价为负数，本轮不写入")
        occ_by_type[rt] += 1
        rev_by_type[rt] += price

    for item, price in unassigned_entries or ():
        if item.get("hourRoom"):
            continue
        sno = str(item.get("stayNo") or "").strip()
        if sno and sno in seen_stays:
            continue
        if sno:
            seen_stays.add(sno)
        rt = str(item.get("roomTypeNo") or "").strip()
        check(rt in counts, f"去呼呼未排房订单包含未知房型 {rt}，本轮不写入")
        num = to_int(item.get("roomNum", 1), f"unassigned({sno}).roomNum")
        check(num >= 1 and price >= 0, f"去呼呼未排房订单 {sno} 房数或房价无效，本轮不写入")
        occ_by_type[rt] += num
        rev_by_type[rt] += price * Decimal(num)

    hour = snapshot.replace(minute=0, second=0, microsecond=0)
    base = batch(hotel_id, hotel_name, snapshot)
    rows = []
    for rt in sorted(counts):
        rname, avail, over = counts[rt]
        total, occ, stop = total_by_type.get(rt, 0), occ_by_type.get(rt, 0), stop_by_type.get(rt, 0)
        check(avail + occ + stop - over == total,
              f"去呼呼房型「{rname}」房量不守恒（可售 {avail} + 已售 {occ} + 停用 {stop} - 超订 {over} != 总房 {total}），请稍后重试")
        if not (total or occ or avail or over):
            continue
        rev = rev_by_type.get(rt, Decimal("0")).quantize(Q4, rounding=ROUND_HALF_UP)
        rows.append({
            **base, "snapshot_hour": hour, "stay_date": stay_date, "room_type_name": rname,
            "pms_room_type_id": rt, "total_rooms": Decimal(total).quantize(Q4),
            "available_rooms": Decimal(avail).quantize(Q4), "occupied_rooms": Decimal(occ).quantize(Q4),
            "overbooking_rooms": Decimal(over).quantize(Q4), "room_revenue": rev,
            "adr": rate(rev, occ), "revpar": rate(rev, total),
        })
    check(bool(rows), "去呼呼当日无有效房型数据，本轮不写入")
    return rows


def _unassigned_entries(api, stay_date: date) -> list[tuple[dict, Decimal]]:
    day, tomorrow = stay_date.isoformat(), (stay_date + timedelta(days=1)).isoformat()
    daily = api("GET", "/api/remote/getHotelDailyAssignRooms.do", params={"startDate": day, "endDate": tomorrow}, label="未排房统计")
    check(isinstance(daily, list), "去呼呼未排房统计返回格式无效")
    if not any(str(x.get("date") or "").strip() == day and int(x.get("roomCount") or 0) > 0 for x in daily):
        return []
    entries, page, total_pages = [], 1, 1
    while page <= total_pages:
        check(page <= 50, "去呼呼未排房订单分页异常，本轮不写入")
        pg = api("GET", "/api/remote/getHotelDailyAssignRoomOrderList.do",
                 params={"pageNum": page, "pageSize": 30, "startDate": day, "endDate": day}, label="未排房订单列表")
        check(isinstance(pg, dict) and isinstance(pg.get("list") or [], list), "去呼呼未排房订单列表返回格式无效")
        total_pages = int(pg.get("pageCount") or 0)
        for item in pg.get("list") or []:
            sno = str(item.get("stayNo") or "").strip()
            check(bool(sno), "去呼呼未排房订单缺少 stayNo，本轮不写入")
            raw = item.get("realPrice")
            if raw is not None and str(raw).strip() != "":
                price = dec(raw, f"unassigned({sno}).realPrice")
            else:
                dp = api("GET", "/api/order/queryDayPrice.do", params={"stayNo": sno}, label="订单每日房价")
                hit = [p for p in ((dp or {}).get("priceList") or []) if str(p.get("date") or "").strip() == day]
                check(len(hit) == 1, f"去呼呼未排房订单 {sno} 缺少 {day} 房价")
                price = dec(hit[0].get("price"), f"unassigned({sno}).price")
            entries.append((item, price))
        page += 1
    return entries


def collect(hotel_id: str, username: str, password: str, configured_name: str, *, clock=now_shanghai) -> list[dict]:
    snapshot = clock()
    stay_date = snapshot.date()
    span = {"startDate": stay_date.isoformat(), "endDate": (stay_date + timedelta(days=1)).isoformat()}
    with quhuhu_session(username, password, configured_name) as (hotel_name, api):
        rooms = api("POST", "/api/remote/getRooms.do?formType=true", data={}, label="房间列表")
        counts = api("GET", "/api/roomStatus/queryAllValidRoomTypeCount.do", params=span, label="可售房型统计")
        orders = api("POST", "/api/remote/getOrderInfos.do?formType=true", data=span, label="在住与预抵订单")
        stops = api("GET", "/api/remote/getRoomStopUse.do", params=span, label="停用与锁房列表")
        invs = api("POST", "/api/remote/getHotelInventories.do?formType=true", data=span, label="远期库存汇总")
        rate_info = (api("GET", "/api/roomStatus/queryRentalRate.do", params={}, label="实时出租率") or {}).get("rentalRateInfo")
        unassigned = _unassigned_entries(api, stay_date)
    check(clock().date() == stay_date, "去呼呼采集跨过日期边界，本轮不写入")
    return build_room_status_rows(
        rooms=rooms or [], room_type_counts=counts or [], orders=orders or [],
        stop_uses=stops or [], hotel_inventories=invs or [], rental_rate=rate_info,
        unassigned_entries=unassigned, stay_date=stay_date, snapshot=snapshot,
        hotel_id=hotel_id, hotel_name=hotel_name,
    )


def execute(hotel_id, username, password, configured_name, snapshot, dry):
    rows = collect(hotel_id, username, password, configured_name, clock=lambda: snapshot)
    if not dry:
        sync_mysql(rows)
    return (f"{rows[0]['stay_date']}（{rows[0]['hotel_name']}）{len(rows)} 个房型，"
            f"总房={sum(int(r['total_rooms']) for r in rows)}，"
            f"可售={sum(int(r['available_rooms']) for r in rows)}，"
            f"已售={sum(int(r['occupied_rooms']) for r in rows)}，"
            f"预计房费={sum(r['room_revenue'] for r in rows):.2f}")


def main(argv=None) -> int:
    return run("room_status", argv, execute)


if __name__ == "__main__":
    raise SystemExit(main())
