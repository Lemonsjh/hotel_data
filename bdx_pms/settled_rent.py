"""北斗星 40005 营业收入报表的全店房租小计。"""
from decimal import Decimal, ROUND_HALF_UP

from bdx_pms.room_analysis import number, request_json


def check_room_revenue(session, day, value, *, report, source):
    context = f"北斗星 {report} {day}"
    payload = request_json(
        session, "POST", "/Report/GetBusinessIncome", referer="/Report/BusinessIncome?ID=40005",
        json={"queryDate": day.isoformat(), "floorBuild": "", "hideData": "0"}, report=report,
    )
    data = payload.get("data")
    if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
        raise ValueError(f"{context} 营业收入报表明细无效")
    amounts = [number(item.get("dr"), "房租小计", context) for item in data if item.get("zwdm") == "F001"]
    if len(amounts) != 1:
        raise ValueError(f"{context} 营业收入报表的房租小计缺失或重复")
    total = amounts[0].quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if total != value:
        raise ValueError(f"{context} {source}房费 {value:.2f} 与营业收入报表房租小计 {total:.2f} 不一致")
