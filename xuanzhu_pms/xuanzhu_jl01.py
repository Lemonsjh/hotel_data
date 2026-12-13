"""选住新报表中心的 JL01 房型经营日报。"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xuanzhu_pms.common import MAPPING_PLATFORM, SOURCE, batch, check, metric, now_shanghai, run
from bdx_pms.room_performance_storage import collection_dates, sync_mysql
from xuanzhu_pms.report_center import report_session
from xuanzhu_pms.xuanzhu_jy01 import REPORT_PATH as JY01_PATH, report_rows

REPORT_PATH = "/manager/roomTypeSaleListData"
METRICS = dict(room_nights="num", room_revenue="dataRoomAmount", occupancy_rate="rentPercentTotalRoom",
               adr="average", revpar="revPar")
TOTALS = ("room_nights", "room_revenue")

def room_metrics(payload, fields, totals, label, *, optional=()):
    rows = []
    summary = None
    for item in payload:
        check(isinstance(item, dict), f"{label} 房型明细格式异常")
        name = str(item.get("roomTypeName") or "").strip()
        if name == "合计" and not item.get("roomTypeId"):
            check(summary is None, f"{label} 返回重复合计")
            summary = {column: metric(item.get(fields[column]), fields[column]) for column in totals}
            continue
        native_id = metric(item.get("roomTypeId"), "roomTypeId", integer=True)
        check(name and native_id > 0, f"{label} 缺少房型名称或有效 ID")
        rows.append({
            "room_type_name": name, "pms_rate_room_type_id": str(native_id),
            **{column: None if column in optional and item.get(field) is None else metric(item.get(field), field)
               for column, field in fields.items()},
        })
    if (len({row["room_type_name"] for row in rows}) != len(rows)
            or len({row["pms_rate_room_type_id"] for row in rows}) != len(rows)):
        raise ValueError(f"{label} 返回重复房型名称或 ID")
    if payload and (summary is None or any(sum(r[column] for r in rows) != summary[column] for column in totals)):
        raise ValueError(f"{label} 房型明细与报表合计不符")
    return rows

def transform(payload, day, hotel_id, hotel_name, snapshot):
    rows = room_metrics(payload, METRICS, TOTALS, f"选住 JL01 {day}")
    return [dict(batch(hotel_id, hotel_name, snapshot), business_date=day, **row) for row in rows]

def room_report(query, start, end):
    return query(REPORT_PATH, dict(times=[str(start), str(end)], orderBy="", orderType=""), result_type=list)

def collect(hotel_id, hotel_code, cookie, snapshot):
    yesterday, prior_year = collection_dates(snapshot.date())
    date_text = yesterday.isoformat()
    with report_session(cookie, hotel_code) as (hotel_name, query):
        daily = report_rows(query(JY01_PATH, {"begin": date_text, "end": date_text}), [yesterday])
        if daily is None:
            return None
        rows = transform(room_report(query, yesterday, yesterday), yesterday, hotel_id, hotel_name, snapshot)
        check(rows, f"选住 JL01 昨日 {yesterday} 未返回房型明细")
        check(all(sum(r[k] for r in rows) == daily[yesterday][k] for k in TOTALS), "选住 JL01 房费或间夜与 JY01 不符")
        prior = room_report(query, prior_year, prior_year)
        rows.extend(transform(prior, prior_year, hotel_id, hotel_name, snapshot))
    check(now_shanghai().date() == snapshot.date(), "选住 JL01 采集跨日，保留上次数据")
    return rows

def execute(hotel_id, code, cookie, snapshot, dry):
    rows = collect(hotel_id, code, cookie, snapshot)
    if rows is None:
        return None
    if not dry:
        sync_mysql(rows, source=SOURCE, mapping_platform=MAPPING_PLATFORM)
    action = "验证" if dry else "入库"
    for day in collection_dates(snapshot.date()):
        daily = [row for row in rows if row["business_date"] == day]
        if daily:
            print(f"选住 JL01 {day} {action}完成，{len(daily)} 个房型，"
                  f"{sum(r['room_nights'] for r in daily)} 间夜，房费 {sum(r['room_revenue'] for r in daily):.2f} 元。")
        else:
            print(f"选住 JL01 {day} 无房型明细，保留历史记录。")
    return ""

def main(argv=None):
    return run("jl01", argv, now_shanghai, execute)

if __name__ == "__main__":
    raise SystemExit(main())
