"""选住报表的命令行、门店配置与采集窗口。"""
import argparse
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
import os
import sys

SOURCE = "PMS（选住）"
MAPPING_PLATFORM = "pms_xuanzhu"
SHANGHAI = timezone(timedelta(hours=8))

def now_shanghai():
    return datetime.now(SHANGHAI).replace(tzinfo=None)

def settings():
    return tuple(os.getenv(k, "").strip() for k in ("HOTEL_ID", "XUANZHU_HOTEL_CODE", "XUANZHU_COOKIE"))

def check(valid, message):
    if not valid:
        raise ValueError(message)

def metric(value, field, *, integer=False):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"选住缺少有效字段 {field}") from None
    check(number.is_finite() and (not integer or number >= 0 and number == number.to_integral_value()), f"选住字段 {field} 无效")
    return int(number) if integer else number

def batch(hotel_id, hotel_name, snapshot):
    return dict(hotel_id=hotel_id, hotel_name=hotel_name, source_platform=SOURCE, snapshot_time=snapshot)

def run(name, argv, clock, execute, history=None):
    parser = argparse.ArgumentParser(description=f"选住 {name}")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只读验证，不写库")
    if history:
        option = "--dry-run-latest" if name == "jy03" else "--dry-run-yesterday"
        mode.add_argument(option, dest="recent", action="store_true", help="只读验证日常更新")
    args = parser.parse_args(argv)
    recent = getattr(args, "recent", False)
    dry = args.dry_run or recent
    stamp = clock()
    if name != "room_status":
        stamp = stamp.replace(microsecond=0)
    if name not in ("jd01", "room_status") and stamp.hour < 5 and not dry:
        print(f"SKIP [{name}] 选住 {name.upper()} 在北京时间 05:00 后采集。")
        return 0
    try:
        hotel, code, cookie = settings()
        check(hotel and code and cookie, "请配置酒店 ID，并在配置页登录选住 PMS")
        if history and not dry:
            from ota_mysql_writer import connect_mysql
            with connect_mysql() as connection:
                recent = history(connection, hotel, source=SOURCE)
        summary = execute(hotel, code, cookie, stamp, dry, **({"initialized": recent} if history else {}))
        if summary is None:
            print(f"SKIP [{name}] 选住昨日营业日尚未开放查询，下轮重试。")
        elif summary:
            print(f"选住 {name.upper()} {'验证' if dry else '入库'}完成，{summary}")
        return 0
    except Exception as exc:
        expected = (ValueError, RuntimeError) if name in ("jd01", "jd02") else (ValueError,)
        message = str(exc) if isinstance(exc, expected) else f"选住 {name.upper()} 执行失败（{type(exc).__name__}）"
        print(message, file=sys.stderr)
    return 1
