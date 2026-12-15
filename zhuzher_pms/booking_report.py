"""住哲云 JD01：按每间房的预计抵店日期刷新前台全部状态预订。"""
import argparse
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.booking_storage import booking_windows, initial_marker, sync_mysql
from zhuzher_pms.collector import SOURCE, front_desk, order_pages, parts, plain
from zhuzher_pms.daily_report import number


def details(row, start, end):
    count = int(plain(row[14]))
    status = re.fullmatch(r"(预订|取消|NoShow)\s*[:：]\s*(\d+)", plain(row[16]))
    if not status or count < 1 or int(status[2]) != count:
        raise ValueError("住哲云 JD01 状态与预订房数不符")
    names, rates, arrivals, departures = map(parts, (row[8], row[9], row[12], row[13]))
    if len(names) == 1:
        names *= count
    if not rates and status[1] != "预订":
        rates = [None] * count
    if not len(names) == len(rates) == len(arrivals) == len(departures) == count:
        raise ValueError("住哲云 JD01 房型、价格或抵离时间与房数不符")

    # 平台按预住区间返回跨期订单，仅保留本窗口内预计抵店的房间。
    groups = Counter()
    for name, rate, arrival, departure in zip(names, rates, arrivals, departures):
        checkin = datetime.fromisoformat(arrival)
        if start <= checkin.date() <= end:
            price = number(rate, "JD01") if rate is not None else None
            groups[name, price, checkin, datetime.fromisoformat(departure)] += 1
    for (name, price, checkin, checkout), qty in groups.items():
        yield dict(order_id=plain(row[0]), guest_source=plain(row[1]) or None, operator_name=plain(row[2]) or None,
                   contact=plain(row[3]) or None, room_type_name=name, room_price=price, room_count=qty,
                   guarantee_method=plain(row[10]) or None, arrival_time=checkin, departure_time=checkout,
                   booking_status=status[1], remarks=plain(row[17]) or None)


def collect(get, stamp, hotel_id, hotel_name, windows):
    rows = []
    for start, end in windows:
        # 预住时间选“全部”，抵店、离店筛选各占两个参数，状态留空表示全部。
        args = [""] * 20
        args[3], args[4], args[6] = "0", str(start), str(end)
        seen = set()
        for row in order_pages(get, "book", args):
            order = plain(row[0])
            if not order or order in seen:
                raise ValueError("住哲云 JD01 预订单号缺失或分页重复")
            seen.add(order)
            rows.extend(dict(item, hotel_id=hotel_id, hotel_name=hotel_name, source_platform=SOURCE,
                             snapshot_time=stamp) for item in details(row, start, end))
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    dry_run = parser.parse_args().dry_run
    with front_desk() as (get, stamp, hotel_id, hotel_name):
        marker = initial_marker(hotel_id, os.environ["ZHUZHER_HOTEL_CODE"], provider="zhuzher")
        initial = not marker.exists()
        windows = booking_windows(stamp.date(), initial)
        rows = collect(get, stamp, hotel_id, hotel_name, windows)
    if not dry_run:
        sync_mysql(rows, hotel_id, windows, stamp, source=SOURCE, mapping_platform="pms_zhuzher")
        if initial:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
    print(f"住哲云 JD01 {windows[0][0]} 至 {windows[-1][1]}，{len(rows)} 行，"
          f"各状态房数 {dict(sum_counts(rows))}，" + ("只读验证通过" if dry_run else "入库完成"))


def sum_counts(rows):
    counts = Counter()
    for row in rows:
        counts[row["booking_status"]] += row["room_count"]
    return counts


if __name__ == "__main__":
    main()
