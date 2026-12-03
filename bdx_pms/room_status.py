"""Parse Beidouxing's paired room-type and dated inventory tables."""

import re
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser


_SUMMARY_ROWS = {"总计", "出租率", "平均房价"}
_COUNTS = re.compile(r"([0-9]+)\s*/\s*(-?[0-9]+)")


@dataclass
class _Cell:
    attrs: dict[str, str | None]
    parts: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(self.parts).strip()


class _BodyRows(HTMLParser):
    """Keep tbody cells, including cells with implicit closing tags."""

    def __init__(self, html: str):
        super().__init__()
        self.rows: list[list[_Cell]] = []
        self._in_body = False
        self._row: list[_Cell] | None = None
        self._cell: _Cell | None = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "tbody":
            self._in_body = True
        elif tag == "tr" and self._in_body:
            self._row = []
            self.rows.append(self._row)
            self._cell = None
        elif tag == "td" and self._row is not None:
            self._cell = _Cell(dict(attrs))
            self._row.append(self._cell)

    def handle_endtag(self, tag):
        if tag in {"td", "tr", "tbody"}:
            self._cell = None
        if tag in {"tr", "tbody"}:
            self._row = None
        if tag == "tbody":
            self._in_body = False

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.parts.append(data)


def parse_room_remain(payload: dict, stay_date: date) -> list[dict]:
    """Read the displayed occupied/available counts for one stay date."""
    tables = payload.get("html") if isinstance(payload, dict) else None
    if not isinstance(tables, dict) or not all(isinstance(tables.get(key), str) for key in ("RoomType", "Detail")):
        raise ValueError("北斗星远期房态缺少房型或明细表")

    types = [row for row in _BodyRows(tables["RoomType"]).rows if row and row[0].text not in _SUMMARY_ROWS]
    detail_rows = [[cell for cell in row if cell.attrs.get("roomtype")] for row in _BodyRows(tables["Detail"]).rows]
    details = [row for row in detail_rows if row]
    if not types or len(types) != len(details):
        raise ValueError("北斗星远期房态房型行与明细行数量不符")

    results, seen = [], set()
    target_date = stay_date.isoformat()
    for type_row, detail_row in zip(types, details):
        if len(type_row) != 2 or not type_row[0].text or not re.fullmatch(r"[0-9]+", type_row[1].text):
            raise ValueError("北斗星远期房态的房型名称或总房数无效")
        codes = {cell.attrs["roomtype"] for cell in detail_row}
        dates = [cell.attrs.get("date") for cell in detail_row]
        cells = [cell for cell in detail_row if cell.attrs.get("date") == target_date]
        if len(codes) != 1 or None in dates or len(set(dates)) != len(dates) or len(cells) != 1:
            raise ValueError("北斗星远期房态的房型或入住日明细不完整")

        code = cells[0].attrs["roomtype"].strip()
        counts = _COUNTS.fullmatch(cells[0].text)
        if not code or code in seen or not counts:
            raise ValueError("北斗星远期房态的房型编号或房量明细无效")
        seen.add(code)
        occupied, available = map(int, counts.groups())
        results.append({
            "pms_room_type_id": code,
            "room_type_name": type_row[0].text,
            "total_rooms": int(type_row[1].text),
            "occupied_rooms": occupied,
            "available_rooms": available,
            "overbooking_rooms": None,
        })
    return results
