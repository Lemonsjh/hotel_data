"""读取本机配置中指定酒店的余乐通历史房型号。"""
from __future__ import annotations

import json
from pathlib import Path


ALIAS_FILE = Path(__file__).with_name("room_type_aliases.json")


def apply_room_type_aliases(mapping: dict[str, str], hotel_id: str) -> dict[str, str]:
    try:
        content = json.loads(ALIAS_FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(content, dict) or not hotel_id or content.get("_hotel_id") != hotel_id:
        return {}

    applied: dict[str, str] = {}
    used = set(mapping.values())
    for name, spec in content.items():
        if name.startswith("_") or not (name := name.strip()) or name in mapping:
            continue
        value = spec.get("pms_room_type_id") if isinstance(spec, dict) else spec
        ident = value.strip() if isinstance(value, str) else ""
        if not ident or ident in used:
            continue
        mapping[name] = ident
        used.add(ident)
        applied[name] = ident
    return applied
