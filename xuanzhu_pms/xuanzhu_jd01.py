"""选住收银台预定管理，按预计到店日期同步正常预订。"""
from datetime import datetime
from html import unescape
from pathlib import Path
import re
import sys
from itertools import count

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xuanzhu_pms.common import MAPPING_PLATFORM, SOURCE, batch, check, metric, now_shanghai, run
from bdx_pms.booking_storage import booking_windows, initial_marker, sync_mysql
from xuanzhu_pms.xuanzhu_room_status import CASHIER, cashier_session, request

BOOKINGS = CASHIER + "/cashier/do/bookOrder/list"
PAGE_SIZE = 50

def text(fragment):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", fragment)).split())

def required(pattern, html, label):
    match = re.search(pattern, html, re.S)
    check(match, f"选住 JD01 缺少{label}，保留原数据")
    return match[1]

def amount(fragment):
    return metric(text(fragment).replace(",", ""), "JD01 金额")

def parse_order(block, start, end):
    def section(begin, finish):
        return required(f"<!--{begin}-->(.*?)<!--{finish}-->", block, begin)

    check(text(required('class="status_div"[^>]*>(.*?)</div>', block, '预订状态')) == '正常', "选住 JD01 混入非正常预订")
    order = required(r'id="arriveTime_(YD\d+)"', block, "预订单号")
    try:
        arrival, departure = (
            datetime.fromisoformat(required(fr'id="{key}_{order}"\s+value="([^"]+)"', block, key))
            for key in ("arriveTime", "leaveTime")
        )
        booked = datetime.strptime(text(section("预订时间", "操作")), "%y-%m-%d %H:%M:%S")
    except ValueError:
        raise ValueError("选住 JD01 预订或预抵预离时间异常") from None
    check(start <= arrival.date() <= end and departure >= arrival, "选住 JD01 预抵日期超出范围或预离时间异常")

    contact = section("预订人start", "预订人end")
    channel = section("类型、详情start", "类型详情end")
    source = re.search(r'class="text_overflow"[^>]*>(.*?)</div>', channel, re.S)
    base = dict(order_id=order, booking_time=booked, arrival_time=arrival, departure_time=departure,
                contact=text(required(r"<div\b[^>]*>(.*?)</div>", contact, "预订人")) or None,
                guest_source=text(source[1] if source else channel) or None, booking_status="预订中",
                room_price=amount(section("平均房价", "入住类型")))
    paid = amount(section("已付款start", "已付款end"))
    # 仅取显示区，提示框会重复展示房型和房数。
    room_html = section("房型房号start", "房型房号end").split('slot="content"')[0]
    rooms = re.findall(r'<div class="room_type_center_overflow">(.*?)</div>', room_html, re.S)
    check(rooms, "选住 JD01 缺少预订房型")
    for index, room in enumerate(rooms):
        match = re.fullmatch(r"(.+?)\s*[xX×]\s*([1-9]\d*)", text(room))
        check(match, "选住 JD01 无法识别房型或房数")
        # 已付款是订单级金额，同一订单只记一次。
        yield dict(base, room_type_name=match[1], room_count=int(match[2]), prepayment=paid if not index else None)

def parse_page(html, page):
    check(f'name="pageNo" value="{page}"' in html and 'optItem-active">正常' in html, "选住 JD01 状态或页码不符")
    total = int(required(r'optItem-active">自定义\s*<span class="optCount">(\d+)</span>', html, "预抵筛选总数"))
    # 订单内部可能嵌入餐券表格，不能用 tr 结束标签切割。
    blocks = html.split("<!--状态start-->")[1:]
    check(len(blocks) == min(PAGE_SIZE, total - (page - 1) * PAGE_SIZE), "选住 JD01 预订分页不完整")
    return total, blocks

def fetch_window(session, start, end):
    params = dict(simple=1, status=1, dateType=99, pageSize=PAGE_SIZE,
                  startArriveTime=f"{start} 00:00:00", endArriveTime=f"{end} 23:59:59")
    rows, seen = [], set()
    expected = None
    for page in count(1):
        response = request(session, "GET", BOOKINGS, params={**params, "pageNo": page}, allow_redirects=False)
        total, blocks = parse_page(response.text, page)
        check(expected is None or expected == total, "选住 JD01 翻页期间预订总数发生变化")
        expected = total
        for block in blocks:
            details = list(parse_order(block, start, end))
            order = details[0]["order_id"]
            check(order not in seen, "选住 JD01 预订单分页重复")
            seen.add(order)
            rows.extend(details)
        if len(seen) == total:
            return rows

def execute(hotel_id, code, cookie, snapshot, dry):
    marker = initial_marker(hotel_id, code, provider="xuanzhu")
    initial = not marker.exists()
    windows = booking_windows(snapshot.date(), initial)
    with cashier_session(cookie, code) as (session, hotel_name, _):
        base = batch(hotel_id, hotel_name, snapshot)
        rows = [dict(base, **row) for start, end in windows for row in fetch_window(session, start, end)]
    check(now_shanghai().date() == snapshot.date(), "选住 JD01 采集跨日，保留原数据")
    if not dry:
        sync_mysql(rows, hotel_id, windows, snapshot, source=SOURCE, mapping_platform=MAPPING_PLATFORM)
        if initial:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
    return (f"{windows[0][0]} 至 {windows[-1][1]} "
          f"{len({r['order_id'] for r in rows})} 单，{sum(r['room_count'] for r in rows)} 间。")

def main(argv=None):
    return run("jd01", argv, now_shanghai, execute)

if __name__ == "__main__":
    raise SystemExit(main())
