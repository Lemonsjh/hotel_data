from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from ctrip_config import DEFAULT_HOTEL_NAME
from ctrip_flow_conversion_data import FlowBrowserClient
from ota_mysql_writer import sync_metric_history_table


API_URL = "https://ebooking.ctrip.com/restapi/soa2/23958/getRadarInfo"
TABLE_NAME = "ctrip_ota_business_radar"
FACTORS = {
    "information": "information_score",
    "attractiveness": "attractiveness_score",
    "quality": "quality_score",
    "operation": "operation_score",
    "service_fee": "service_fee_score",
}
GRADES = {
    "city_grade": ("realtimeCityRanking", "text"),
    "city_star_grade": ("cityStarRankDetail", "rankText"),
    "business_zone_grade": ("zoneRankDetail", "rankText"),
    "competitor_grade": ("competitorRanking", "text"),
}
HEADERS = [
    "hotel_id", "hotel_name", "platform_scope", "business_date", "snapshot_time",
    *FACTORS.values(), *GRADES,
]


def build_row(payload: dict[str, Any], hotel_id: str, captured_at: datetime) -> list[Any]:
    if (payload.get("resStatus") or {}).get("rcode") != 200:
        raise RuntimeError("携程经营雷达图接口未返回成功")
    overview = payload.get("overview") or {}
    factor_rows = overview.get("factors") or []
    scores = {row.get("factorCode"): row.get("score") for row in factor_rows}
    if any(type(scores.get(code)) not in (int, float) or not 0 <= scores[code] <= 5 for code in FACTORS):
        raise RuntimeError("携程综合经营表现的五项得分不完整或超出范围")
    grades = [(overview.get(section) or {}).get(key) or None for section, key in GRADES.values()]
    return [
        hotel_id, DEFAULT_HOTEL_NAME, "ctrip", captured_at.date(), captured_at,
        *(scores[code] for code in FACTORS), *grades,
    ]


def main() -> int:
    hotel_id = os.environ.get("HOTEL_ID", "").strip()
    if not hotel_id:
        raise RuntimeError("请先配置酒店 ID")

    with FlowBrowserClient() as client:
        captured_at = datetime.now()
        payload = client.post_json(API_URL, {"checkInDate": captured_at.date().isoformat()})
    row = build_row(payload, hotel_id, captured_at)
    sync_metric_history_table(
        TABLE_NAME, HEADERS, [row], {"hotel_id", "platform_scope", "business_date"}, 29,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
