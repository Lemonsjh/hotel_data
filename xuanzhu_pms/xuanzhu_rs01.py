"""选住新报表中心的 RS01 房费明细。"""

from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xuanzhu_pms.common import MAPPING_PLATFORM, SOURCE, batch, check, metric, now_shanghai, run
from bdx_pms.daily_storage import collection_dates
from bdx_pms.room_revenue_storage import ROW_KEY, has_history, sync_mysql
from xuanzhu_pms.report_center import report_session
from xuanzhu_pms.xuanzhu_jd02 import cashier_pages, cashier_page, cashier_session, request
from xuanzhu_pms.xuanzhu_jy01 import REPORT_PATH as JY01_PATH, report_rows

REPORT_ROOT = "/business-day-report/"
FEE_FILTERS = {
    "ascOrDesc": 1, "checkInTypeList": [], "conOrderNo": "", "guestTypeList": [], "guestTypeTeamList": [],
    "kindList": [], "nameOrRoomNo": "", "orderCloseStatusList": [], "orderTypeCodeList": [],
    "otaChannel": "", "otaChannelList": [], "payOrderNo": "", "payTypeList": [],
}
SALE_FILTERS = {
    "ascOrDesc": None, "checkInType": "", "ext1": "", "guestTypeList": [], "guestTypeTeamList": [],
    "otaChannelList": [], "otaDirectConnect": None, "roomTypeKind": "", "roomTypeName": "", "sort": None,
}
FEE_FIELDS = dict(room_type_name="roomType", guest_name="userName", customer_source="otaChannel",
                  stay_type="checkInType", price_type="priceTypeName", operator_name="handler")
BASE_CHARGES = {"全天房费", "钟点房费", "特殊房费", "起步房费"}

def text(value):
    return str(value).strip() if value is not None else ""

def amount(value, field):
    return metric(text(value).replace(",", ""), field)

def optional_price(value, field):
    return amount(value, field) if text(value) else None

def read_details(payload, dates, label):
    check(isinstance(payload.get('list'), list), f"选住 RS01 未返回{label}明细")
    for item in payload["list"]:
        check(isinstance(item, dict), f"选住 RS01 {label}明细格式无效")
        day = date.fromisoformat(text(item.get("reportDate"))[:10])
        check(dates[0] <= day <= dates[-1], f"选住 RS01 {label}返回查询范围外的营业日 {day}")
        yield day, item

def fee_rows(payload, daily, dates, hotel_id, hotel_name, snapshot):
    rows, stays, sums = [], defaultdict(list), defaultdict(int)
    base = batch(hotel_id, hotel_name, snapshot)
    for day, item in read_details(payload, dates, "房费"):
        room, payment_id, subject = (text(item.get(k)) for k in ("roomNo", "payId", "feeType"))
        check(room and payment_id not in ('', '0') and subject, f"选住 RS01 {day} 缺少房号、流水 ID 或收费科目")
        paid = amount(item.get("payAmount"), "payAmount")
        row = dict(base, business_date=day, room_no=room, charge_subject=subject, room_fee=paid, room_nights=None,
                   source_payment_id=payment_id, order_id=text(item.get("otaOrderNo")),
                   **{key: text(item.get(field)) or None for key, field in FEE_FIELDS.items()})
        rows.append(row)
        sums[day] += paid
        stay_id = text(item.get("checkTransId"))
        if stay_id:
            stays[day, stay_id].append(row)

    check(len({tuple(row[field] for field in ROW_KEY) for row in rows}) == len(rows), "选住 RS01 房费明细唯一键重复")
    summary = payload.get("total")
    if not isinstance(summary, dict) or sum(sums.values()) != amount(summary.get("totalPayAmount"), "totalPayAmount"):
        raise ValueError("选住 RS01 的 payAmount 明细与平台合计不符")
    for day in dates:
        expected, actual = daily[day]["room_revenue"], sums[day]
        check(actual == expected, f"选住 RS01 {day} 房费与 JY01 不符，流水 {actual:.2f}，日报 {expected:.2f}")
    return rows, stays

def cashier_arrivals(cookie, hotel_code, wanted, first_day):
    """只按完整入住单号匹配。已退房列表按实际退房时间倒序。"""
    found = defaultdict(set)
    with cashier_session(cookie, hotel_code) as (session, _, _):
        for status in ("在住", "已退房"):
            for records in cashier_pages(session, status, pause=True, fetch=request, parse=cashier_page):
                for stay_id, row in records:
                    if stay_id not in wanted or not row["入住时间"]:
                        continue
                    arrived = datetime.fromisoformat(row["入住时间"])
                    if status == "在住" or arrived <= datetime.fromisoformat(row["退房时间"]):
                        found[stay_id].add(arrived)
                if wanted <= found.keys():
                    return found
                if status == "已退房" and datetime.fromisoformat(records[-1][1]["退房时间"]).date() < first_day:
                    break
    return found

def enrich_stays(payload, dates, stays, *, expected_dates=(), sales_dates=None, fallback=None):
    sales, arrivals = defaultdict(list), defaultdict(set)
    returned_days = set()
    unresolved = 0
    for day, item in read_details(payload, sales_dates or dates, "客房销售"):
        stay_id = text(item.get("checkTransId"))
        checked_in = text(item.get("checkinTime"))
        if stay_id and checked_in:
            arrivals[stay_id].add(datetime.fromisoformat(checked_in))
        if day < dates[0] or day > dates[-1]:
            continue
        returned_days.add(day)
        nights = amount(item.get("rentNum"), "rentNum")
        if stay_id:
            sales[day, stay_id].append((text(item.get("roomNo")), nights, item))
        elif nights:
            unresolved += 1
    missing = set(expected_dates) - returned_days
    if missing:
        raise ValueError(f"选住 RS01 客房销售明细缺少有间夜的营业日 {min(missing)}")

    wanted = {stay_id for _, stay_id in stays} - arrivals.keys()
    if wanted and fallback:
        extra = fallback(wanted)
        arrivals.update(extra)
        count = sum(len(fees) for (_, key), fees in stays.items() if len(extra.get(key, ())) == 1)
        print(f"选住 RS01 收银台宾客列表补充 {count} 条流水的入住时间。")

    # 入住时间属于整张入住单，间夜和房价仍只归属当日主流水。
    for (_, stay_id), fees in stays.items():
        times = arrivals.get(stay_id, ())
        for fee in fees:
            fee["checkin_time"] = next(iter(times)) if len(times) == 1 else None

    for key, room_sales in sales.items():
        sales_nights = {nights for _, nights, _ in room_sales if nights}
        if len(sales_nights) > 1:
            unresolved += 1
            continue
        nights = next(iter(sales_nights), 0)
        matching_sales = {room: item for room, count, item in room_sales if count == nights}
        fees = stays.get(key, ())
        candidates = [fee for fee in fees if fee["room_no"] in matching_sales]
        if not candidates:
            unresolved += bool(nights)
            continue
        for fee in fees:
            fee["room_nights"] = 0
        primary = min(candidates, key=lambda fee: (fee["charge_subject"] not in BASE_CHARGES,
                                                    fee["room_fee"] <= 0, fee["source_payment_id"]))
        sale = matching_sales[primary["room_no"]]
        primary.update(room_nights=nights, room_daily_price=optional_price(sale.get("realPrice"), "realPrice"),
                       rack_rate=optional_price(sale.get("baseNormalPrice"), "baseNormalPrice"))
        if not primary["price_type"]:
            primary["price_type"] = text(sale.get("realPriceType")) or None
    return unresolved

def collect(hotel_id, hotel_code, cookie, snapshot, *, initialized):
    dates = collection_dates(snapshot.date(), initialized)
    window = {"begin": str(dates[0]), "end": str(dates[-1])}
    with report_session(cookie, hotel_code) as (hotel_name, query):
        daily = report_rows(query(JY01_PATH, window), dates)
        if daily is None:
            return None
        settings = query(REPORT_ROOT + "query-conditions/room-fee", window, require_shop_id=False, as_form=True)
        report = (settings.get("conditions") or {}).get("report")
        check(report, "选住 RS01 未返回当前门店的报表类型")
        params = {**window, "report": report}
        fees = query(REPORT_ROOT + "detail/room-fee", {**FEE_FILTERS, **params}, require_shop_id=False)
        rows, stays = fee_rows(fees, daily, dates, hotel_id, hotel_name, snapshot)
        sales_dates = collection_dates(snapshot.date(), False)
        sales_params = {**SALE_FILTERS, **params, "begin": str(sales_dates[0])}
        sales = query(REPORT_ROOT + "detail/room-sale", sales_params, require_shop_id=False)
        unresolved = enrich_stays(sales, dates, stays, sales_dates=sales_dates,
                                  fallback=lambda ids: cashier_arrivals(cookie, hotel_code, ids, dates[0]),
                                  expected_dates=(day for day in dates if daily[day]["room_nights"]))
    check(now_shanghai().date() == snapshot.date(), "选住 RS01 采集跨日，保留旧数据")
    if unresolved:
        print(f"选住 RS01 有 {unresolved} 个入住单无法确认间夜归属，未填入对应间夜。")
    return rows

def execute(hotel_id, code, cookie, snapshot, dry, initialized):
    rows = collect(hotel_id, code, cookie, snapshot, initialized=initialized)
    if rows is None:
        return None
    if not dry:
        sync_mysql(rows, hotel_id, snapshot, initialized=initialized, source=SOURCE, mapping_platform=MAPPING_PLATFORM)
    dates = collection_dates(snapshot.date(), initialized)
    return (f"{dates[0]} 至 {dates[-1]} {len(dates)} 天房费与 JY01 一致，"
          f"{len(rows)} 条流水，房费 {sum(row['room_fee'] for row in rows):.2f} 元，"
          f"去重间夜 {sum(row['room_nights'] or 0 for row in rows)}。")

def main(argv=None):
    return run("rs01", argv, now_shanghai, execute, has_history)

if __name__ == "__main__":
    raise SystemExit(main())
