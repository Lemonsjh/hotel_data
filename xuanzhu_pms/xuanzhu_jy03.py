"""选住新报表中心的 JY03 经营月报。"""

import argparse
from datetime import date, timedelta
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bdx_pms.monthly_report import collection_cutoffs, month_end
from bdx_pms.monthly_storage import DIMENSION, has_history, sync_mysql
from xuanzhu_pms.report_center import report_session
from xuanzhu_pms.xuanzhu_jy01 import METRICS, REPORT_PATH as DAILY_PATH, report_rows
from xuanzhu_pms.xuanzhu_room_status import SOURCE, metric, now_shanghai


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
    if not isinstance(payload.get("total"), dict):
        raise ValueError(f"选住 JY03 {start:%Y-%m} 未返回区间合计")
    return payload["total"]


def monthly_metrics(raw):
    if raw is None:
        return None
    metrics = {
        column: metric(str(raw.get(field)).strip().removesuffix("%"), field, integer=column == "room_count")
        for column, field in METRICS.items()
    }
    if metrics["room_count"] == metrics["room_nights"] == metrics["room_revenue"] == 0:
        return None
    if metrics["room_count"] <= 0 or metrics["room_nights"] < 0:
        raise ValueError("选住 JY03 房日或间夜无效")
    repaired = raw.get("serviceRooms")
    return {**metrics, "maintain_rooms": metric(repaired, "serviceRooms", integer=True) if repaired is not None else None}


def collect(hotel_id, hotel_code, cookie, snapshot, *, initialized):
    cutoffs = collection_cutoffs(snapshot.date(), initialized, anchor_on_yesterday=True)
    latest = cutoffs[-1]
    rows = []
    with report_session(cookie, hotel_code) as (hotel_name, query):
        current = query(REPORT_PATH, {"year": latest.year, "month": latest.month})
        if not current.get("maxDate"):
            raise ValueError("选住 JY03 未返回可查询的最近营业日")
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
                if cutoff == latest:
                    raise ValueError(f"选住 JY03 {start:%Y-%m} 未返回目标月份，保留旧数据")
                print(f"选住 JY03 {start:%Y-%m} 无区间数据，保留旧记录。", flush=True)
                continue
            rows.append({
                "hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE,
                "period_month": start.strftime("%Y-%m"), "dimension_type": DIMENSION, "dimension_name": DIMENSION,
                "snapshot_time": snapshot, **metrics,
            })
            print(f"选住 JY03 {start} 至 {cutoff} 已核对，{metrics['room_count']} 房日，"
                  f"{metrics['room_nights']} 间夜，房费 {metrics['room_revenue']:.2f} 元。", flush=True)
    if now_shanghai().date() != snapshot.date():
        raise ValueError("选住 JY03 采集跨日，保留上次数据")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只读验证首次回补")
    mode.add_argument("--dry-run-latest", action="store_true", help="只读验证日常更新")
    args = parser.parse_args(argv)
    dry_run = args.dry_run or args.dry_run_latest
    snapshot = now_shanghai().replace(microsecond=0)
    if snapshot.hour < 5 and not dry_run:
        print("SKIP [jy03] 选住 JY03 在北京时间 05:00 后采集。")
        return 0
    hotel_id = os.getenv("HOTEL_ID", "").strip()
    hotel_code = os.getenv("XUANZHU_HOTEL_CODE", "").strip()
    cookie = os.getenv("XUANZHU_COOKIE", "").strip()
    try:
        if not (hotel_id and hotel_code and cookie):
            raise ValueError("请配置酒店 ID，并在配置页登录选住 PMS")
        initialized = args.dry_run_latest
        if not dry_run:
            from ota_mysql_writer import connect_mysql

            with connect_mysql() as connection:
                initialized = has_history(connection, hotel_id, source=SOURCE)
        rows = collect(hotel_id, hotel_code, cookie, snapshot, initialized=initialized)
        if rows is None:
            print("SKIP [jy03] 选住昨日营业日尚未开放查询，下轮重试。")
            return 0
        if not dry_run:
            sync_mysql(rows, source=SOURCE)
        print(f"选住 JY03 {'验证' if dry_run else '入库'}完成，{len(rows)} 个月。")
        return 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(f"选住 JY03 执行失败（{type(exc).__name__}）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
