"""聚合余乐通报表的行级异常，供日志和采集摘要使用。"""
from __future__ import annotations

from typing import Any


class RowIssues:
    def __init__(self, subject: str) -> None:
        self.subject = subject
        self.source_rows = 0
        self._counts: dict[str, int] = {}
        self._samples: dict[str, list[str]] = {}

    def seen(self, count: int = 1) -> None:
        self.source_rows += count

    def skip(self, reason: str, detail: str = "") -> None:
        self._counts[reason] = self._counts.get(reason, 0) + 1
        if detail:
            samples = self._samples.setdefault(reason, [])
            if len(samples) < 3:
                samples.append(detail)

    @property
    def total(self) -> int:
        return sum(self._counts.values())

    @property
    def ratio(self) -> float:
        return self.total / self.source_rows if self.source_rows else 0.0

    def summary(self) -> dict[str, Any]:
        return {
            "skipped_total": self.total,
            "skipped_ratio": round(self.ratio, 4),
            "skipped_by_reason": dict(self._counts),
            "skipped_samples": {reason: list(items) for reason, items in self._samples.items()},
        }

    def warnings(self) -> list[str]:
        messages = []
        for reason, count in sorted(self._counts.items(), key=lambda pair: -pair[1]):
            samples = self._samples.get(reason) or []
            example = f"（如 {'；'.join(samples)}）" if samples else ""
            messages.append(f"{self.subject}跳过 {count} 行：{reason}{example}")
        if self.ratio >= 0.2:
            messages.append(f"{self.subject}跳过比例偏高：{self.total}/{self.source_rows} 行（{self.ratio:.0%}）")
        return messages
