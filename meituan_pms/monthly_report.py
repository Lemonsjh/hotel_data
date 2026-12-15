"""美团单 PMS 月报：首次本年和最近三个月同期，后续昨日所属月及同期。"""
from __future__ import annotations

import argparse
from calendar import monthrange
import os
import re
import sys
from datetime import timedelta
from pathlib import Path

import requests

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from collector import BASE_URL, now_shanghai, request_json
import daily_report
from daily_report import ratio
from room_status import metric, room_count
from meituan_pms.retention import cleanup_history

REPORT_URL = BASE_URL + "/hotelpms/api/v1/report/jy05"
TABLE = "jy03_hotel_statistics_month"
SOURCE = "PMS（美团）"


def connect_mysql():
    from ota_mysql_writer import connect_mysql as connect
    return connect()


def needs_initial_backfill(hotel_id, snapshot, connection=None):
    if not hotel_id:
        raise ValueError("请配置酒店 ID")
    owns = connection is None
    connection = connection or connect_mysql()
    try:
        with connection.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM `{TABLE}` WHERE hotel_id=%s AND source_platform=%s "
                        "AND dimension_type=%s AND dimension_name=%s AND period_month BETWEEN %s AND %s",
                        (hotel_id, SOURCE, "总营业指标", "总营业指标", f"{snapshot.year - 1}-01", f"{snapshot.year}-12"))
            return cur.fetchone()[0] == 0
    finally:
        if owns:
            connection.close()


def request_body(org_id, year):
    if not re.fullmatch(r"[0-9]+", org_id):
        raise ValueError("请配置有效的美团 PMS 机构 ID（orgId）")
    return {"orgIds": [org_id], "orgId": org_id, "year": year, "searchCategory": ["Summary"],
            "showCustomerPointRate": True, "showChannelPointRate": True}


def target_months(today, initial):
    day = today - timedelta(days=1)
    first = 1 if initial and day.year == today.year else day.month
    months = {f"{day.year}-{m:02}" for m in range(first, day.month + 1)}
    months.update(f"{day.year - 1}-{m:02}" for m in range(max(first, day.month - 2), day.month + 1))
    return months


def align_prior_period(rows, session, org_id, snapshot, hotel_id, hotel_name, day):
    # 年报只有历史整月。月中只取去年同期逐日合计，月末直接保留整月（包括闰年）。
    if day.day == monthrange(day.year, day.month)[1]:
        return
    end = day.replace(year=day.year - 1)
    prior = next((r for r in rows if r["period_month"] == end.strftime("%Y-%m")), None)
    if prior is None or end.day == monthrange(end.year, end.month)[1]:
        return
    dates = [end.replace(day=d) for d in range(1, end.day + 1)]
    payload = request_json(session, "POST", daily_report.REPORT_URL, json=daily_report.request_body(org_id, dates))
    if payload.get("code") == 10000 and payload.get("data", {}).get("data", {}).get("summaryDetailList") == []:
        rows.remove(prior)
        return
    daily = daily_report.transform(payload, org_id, dates, snapshot, hotel_id, hotel_name)
    if len(daily) != len(dates):
        raise ValueError("去年同期日报日期不完整，保留旧数据")
    for key in ("room_count", "room_nights", "room_revenue"):
        prior[key] = sum(row[key] for row in daily)
    # 日报已经校验过维修房数，但 JY01 的写入行不含该字段。
    prior["maintain_rooms"] = sum(room_count(item["maintainRoomCount"], "maintainRoomCount")
                                  for item in payload["data"]["data"]["summaryDetailList"] if item.get("businessDate"))
    prior.update(rates(prior["room_count"], prior["room_nights"], prior["maintain_rooms"], prior["room_revenue"]))


def rates(total, nights, maintain, revenue):
    return {"occupancy_rate": ratio(nights * 100, total - maintain),
            "adr": ratio(revenue, nights), "revpar": ratio(revenue, total)}


def transform(response, org_id, year, snapshot, hotel_id, hotel_name, *, initial, report_date=None,
              months=None):
    if not isinstance(response, dict) or response.get("code") != 10000:
        raise ValueError("月报接口业务状态无效")
    envelope = response.get("data")
    data = envelope.get("data") if isinstance(envelope, dict) else None
    items = data.get("monthSummaryDetailList") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("月报总营业指标缺失")
    rows, seen = [], set()
    current_month = (report_date or snapshot).strftime("%Y-%m")
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("月报总营业指标无效")
        month = item.get("businessDateMonth")
        if month == "总计":
            continue
        if (not isinstance(month, str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month)
                or int(month[:4]) != year or str(item.get("orgId") or "") != org_id):
            raise ValueError("月报机构或月份与请求不符")
        if month in seen:
            raise ValueError("月报总营业指标月份重复")
        seen.add(month)
        if months is not None and month not in months:
            continue
        if month > current_month or (not initial and month != current_month):
            continue
        total = room_count(item.get("roomCount"), "roomCount")
        nights = room_count(item.get("nightRoomCount"), "nightRoomCount")
        maintain = room_count(item.get("maintainRoomCount"), "maintainRoomCount")
        revenue = metric(item.get("roomRent"), "roomRent")
        if revenue is None or maintain > total:
            raise ValueError("月报房费缺失或房量无效")
        rows.append({"hotel_id": hotel_id, "hotel_name": hotel_name, "source_platform": SOURCE,
                     "period_month": month, "dimension_type": "总营业指标", "dimension_name": "总营业指标",
                     "room_type_id": None, "room_count": total, "room_nights": nights, "room_revenue": revenue,
                     "maintain_rooms": maintain, **rates(total, nights, maintain, revenue),
                     "snapshot_time": snapshot})
    return sorted(rows, key=lambda row: row["period_month"])


def collect(cookie, hotel_id, hotel_name, org_id, *, initial, snapshot=None, session=None, report_date=None,
            standalone=False):
    if not hotel_id or not hotel_name:
        raise ValueError("请配置酒店 ID 和美团 PMS 酒店名称")
    if not cookie.strip() or "\r" in cookie or "\n" in cookie:
        raise ValueError("请先手动登录美团 PMS")
    snapshot = snapshot or now_shanghai()
    months = None
    if standalone:
        report_date = snapshot.date() - timedelta(days=1)
        months = target_months(snapshot.date(), initial)
        years = [report_date.year, report_date.year - 1]
    else:
        report_date = report_date or snapshot.date()
        years = [snapshot.year, snapshot.year - 1] if initial else [report_date.year]
    bodies = [request_body(org_id, year) for year in years]
    owns = session is None
    session = session or requests.Session()
    session.headers.update({"Cookie": cookie, "Accept": "application/json", "Origin": BASE_URL,
                            "Referer": BASE_URL + "/pms-report/home/report/"})
    try:
        rows = []
        for year, body in zip(years, bodies):
            data = request_json(session, "POST", REPORT_URL, json=body)
            rows.extend(transform(data, org_id, year, snapshot, hotel_id, hotel_name,
                                  initial=initial or standalone, report_date=report_date, months=months))
        if standalone and not any(row["period_month"] == report_date.strftime("%Y-%m") for row in rows):
            raise ValueError(f"月报未返回目标月份 {report_date:%Y-%m}，保留旧数据")
        if not rows:
            raise ValueError("月报未返回目标月份，保留旧数据" if initial else
                             f"月报未返回目标月份 {report_date:%Y-%m}，保留旧数据")
        if standalone:
            align_prior_period(rows, session, org_id, snapshot, hotel_id, hotel_name, report_date)
        return sorted(rows, key=lambda row: row["period_month"])
    finally:
        if owns:
            session.close()


def sync_mysql(rows, connection=None):
    if not rows:
        raise ValueError("月报为空，保留旧数据")
    first = rows[0]
    if (len({row["period_month"] for row in rows}) != len(rows)
            or any(not row.get("hotel_id") or not row.get("hotel_name") or row.get("source_platform") != SOURCE
                   or row.get("dimension_type") != "总营业指标" or row.get("dimension_name") != "总营业指标"
                   or any(row[key] != first[key] for key in ("hotel_id", "hotel_name", "snapshot_time")) for row in rows)):
        raise ValueError("月报酒店、批次或维度不一致")
    owns = connection is None
    connection = connection or connect_mysql()
    try:
        with connection.cursor() as cur:
            months = [row["period_month"] for row in rows]
            marks = ', '.join(['%s'] * len(months))
            cur.execute(f"SELECT hotel_id FROM `{TABLE}` WHERE hotel_name=%s AND source_platform=%s "
                        f"AND dimension_type=%s AND dimension_name=%s AND period_month IN ({marks}) FOR UPDATE",
                        (first["hotel_name"], SOURCE, "总营业指标", "总营业指标", *months))
            if any(str(existing[0]) != first["hotel_id"] for existing in cur.fetchall()):
                raise ValueError("同名月报属于其他酒店，拒绝覆盖")
            columns = list(first)
            keys = {"hotel_id", "hotel_name", "source_platform", "period_month", "dimension_type", "dimension_name"}
            cur.executemany(f"INSERT INTO `{TABLE}` ({', '.join(columns)}) VALUES "
                            f"({', '.join('%(' + key + ')s' for key in columns)}) ON DUPLICATE KEY UPDATE "
                            + ', '.join(f"{key}=VALUES({key})" for key in columns if key not in keys), rows)
            cleanup_history(cur, TABLE, first["hotel_id"], first["snapshot_time"])
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        if owns:
            connection.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="美团 PMS 月报总营业指标采集")
    parser.add_argument("--dry-run", action="store_true", help="只读查询本年和去年，不连接数据库")
    args = parser.parse_args(argv)
    try:
        hotel_id = os.environ.get("HOTEL_ID", "").strip()
        snapshot = now_shanghai()
        if snapshot.hour < 5 and not args.dry_run:
            print("SKIP [美团 JY03] 北京时间 05:00 后采集")
            return 0
        initial = True if args.dry_run else needs_initial_backfill(hotel_id, snapshot)
        rows = collect(os.environ.get("MEITUAN_PMS_COOKIE", ""), hotel_id,
                       os.environ.get("MEITUAN_PMS_HOTEL_NAME", "").strip(),
                       os.environ.get("MEITUAN_PMS_ORG_ID", "").strip(), initial=initial, snapshot=snapshot,
                       standalone=True)
        if not args.dry_run:
            sync_mysql(rows)
        print(f"美团 PMS 月报总营业指标{'校验' if args.dry_run else '入库'}完成：{len(rows)} 个月")
        return 0
    except (ValueError, RuntimeError) as exc:
        print(str(exc))
        return 1
    except Exception:
        print("美团 PMS 月报执行失败，请检查数据库配置；本轮未完成入库")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
