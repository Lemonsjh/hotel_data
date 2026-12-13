"""选住新报表中心的 JY03 经营月报。"""

from datetime import date, timedelta
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xuanzhu_pms.common import SOURCE, batch, check, metric, now_shanghai, run
from bdx_pms.monthly_report import collection_cutoffs, month_end
from bdx_pms.monthly_storage import DIMENSION, has_history, sync_mysql
from xuanzhu_pms.report_center import report_session
from xuanzhu_pms.xuanzhu_jy01 import metrics as daily_metrics, REPORT_PATH as DAILY_PATH, report_rows

REPORT_PATH = "/business-day-report/detail/month-complex-report/month"

def month_totals(payload, start, cutoff):
    rows = payload.get("list")
    if rows == []:
        return None
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or rows[0].get("reportDate") != f"{start}~{cutoff}"):
        raise ValueError(f"选住 JY03 {start:%Y-%m} 月报返回的营业日范围不符")
    return rows[0]

def daily_totals(payload, start, cutoff):
    if payload.get("list") == [] and (payload.get("begin"), payload.get("end")) == (str(start), str(cutoff)):
        return None
    days = [start + timedelta(days=offset) for offset in range((cutoff - start).days + 1)]
    if report_rows(payload, days) is None:
        return None
    check(isinstance(payload.get('total'), dict), f"选住 JY03 {start:%Y-%m} 未返回区间合计")
    return payload["total"]

def monthly_metrics(raw):
    if raw is None:
        return None
    metrics = daily_metrics(raw)
    if metrics["room_count"] == metrics["room_nights"] == metrics["room_revenue"] == 0:
        return None
    check(metrics['room_count'] > 0 and metrics['room_nights'] >= 0, "选住 JY03 房日或间夜无效")
    repaired = raw.get("serviceRooms")
    return {**metrics, "maintain_rooms": metric(repaired, "serviceRooms", integer=True) if repaired is not None else None}

def collect(hotel_id, hotel_code, cookie, snapshot, *, initialized):
    cutoffs = collection_cutoffs(snapshot.date(), initialized, anchor_on_yesterday=True)
    latest = cutoffs[-1]
    rows = []
    with report_session(cookie, hotel_code) as (hotel_name, query):
        base = dict(batch(hotel_id, hotel_name, snapshot), dimension_type=DIMENSION, dimension_name=DIMENSION)
        current = query(REPORT_PATH, {"year": latest.year, "month": latest.month})
        check(current.get('maxDate'), "选住 JY03 未返回可查询的最近营业日")
        if date.fromisoformat(current["maxDate"]) < latest:
            return None
        for cutoff in cutoffs:
            start = cutoff.replace(day=1)
            if cutoff == latest:
                raw = month_totals(current, start, cutoff)
            elif cutoff == month_end(cutoff):
                raw = month_totals(query(REPORT_PATH, {"year": cutoff.year, "month": cutoff.month}), start, cutoff)
            else:
                raw = daily_totals(query(DAILY_PATH, {"begin": str(start), "end": str(cutoff)}), start, cutoff)
            metrics = monthly_metrics(raw)
            if metrics is None:
                check(cutoff != latest, f"选住 JY03 {start:%Y-%m} 未返回目标月份，保留旧数据")
                print(f"选住 JY03 {start:%Y-%m} 无区间数据，保留旧记录。", flush=True)
                continue
            rows.append(dict(base, period_month=start.strftime("%Y-%m"), **metrics))
            print(f"选住 JY03 {start} 至 {cutoff} 已核对，{metrics['room_count']} 房日，"
                  f"{metrics['room_nights']} 间夜，房费 {metrics['room_revenue']:.2f} 元。", flush=True)
    check(now_shanghai().date() == snapshot.date(), "选住 JY03 采集跨日，保留上次数据")
    return rows

def execute(hotel_id, code, cookie, snapshot, dry, initialized):
    rows = collect(hotel_id, code, cookie, snapshot, initialized=initialized)
    if rows is None:
        return None
    if not dry:
        sync_mysql(rows, source=SOURCE)
    return f"{len(rows)} 个月。"

def main(argv=None):
    return run("jy03", argv, now_shanghai, execute, has_history)

if __name__ == "__main__":
    raise SystemExit(main())
