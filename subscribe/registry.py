# -*- coding: utf-8 -*-

"""机场注册失败重试登记表。

规则（2026-12-07 用户定）：
- 同一域名连续 3 次注册失败后，下次运行时跳过，不再尝试；
- 15 天冷却期过后，再给一次尝试机会；
- 冷却后重试仍失败，直接列入废弃，不再尝试；
- 注册成功（拿到可用订阅）后清除该域名的记录。

登记表以 JSON 形式保存在与订阅相同的 Gist 里
（airport-registry.json），因为每次定时运行都是全新的
Runner，只有 Gist 能跨运行保存状态。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date, timedelta

MAX_FAILURES = 3
COOLDOWN_DAYS = 15
REGISTRY_FILENAME = "airport-registry.json"

STATUS_ACTIVE = "active"
STATUS_COOLING = "cooling"
STATUS_ABANDONED = "abandoned"


def normalize(domain: str) -> str:
    return (domain or "").strip().lower()


def _parse_day(text: str) -> date | None:
    try:
        return date.fromisoformat((text or "").strip())
    except Exception:
        return None


@dataclass
class RegistryEntry:
    fails: int = 0
    last_try: str = ""  # YYYY-MM-DD
    next_retry: str = ""  # YYYY-MM-DD, only when cooling
    status: str = STATUS_ACTIVE
    last_error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: object) -> RegistryEntry:
        if not isinstance(data, dict):
            return cls()
        try:
            fails = int(data.get("fails", 0) or 0)
        except Exception:
            fails = 0
        status = str(data.get("status", STATUS_ACTIVE) or STATUS_ACTIVE)
        if status not in (STATUS_ACTIVE, STATUS_COOLING, STATUS_ABANDONED):
            status = STATUS_ACTIVE
        return cls(
            fails=max(0, fails),
            last_try=str(data.get("last_try", "") or ""),
            next_retry=str(data.get("next_retry", "") or ""),
            status=status,
            last_error=str(data.get("last_error", "") or ""),
        )


class AirportRegistry:
    """Per-domain registration retry state for Collect runs."""

    def __init__(self, entries: dict[str, RegistryEntry] | None = None) -> None:
        self._entries: dict[str, RegistryEntry] = dict(entries or {})
        self.dirty: bool = False

    def __len__(self) -> int:
        return len(self._entries)

    def summarize(self) -> dict[str, int]:
        summary: dict[str, int] = {STATUS_ACTIVE: 0, STATUS_COOLING: 0, STATUS_ABANDONED: 0}
        for entry in self._entries.values():
            summary[entry.status] = summary.get(entry.status, 0) + 1
        return summary

    def should_attempt(self, domain: str, today: date) -> tuple[bool, str]:
        """Return (allowed, reason). reason is "" when allowed,
        otherwise "cooling" or "abandoned"."""
        entry = self._entries.get(normalize(domain))
        if entry is None:
            return True, ""

        if entry.status == STATUS_ABANDONED:
            return False, "abandoned"

        if entry.fails >= MAX_FAILURES:
            retry_day = _parse_day(entry.next_retry)
            if retry_day is None:
                last = _parse_day(entry.last_try)
                retry_day = (last + timedelta(days=COOLDOWN_DAYS)) if last else None
            if retry_day is not None and today < retry_day:
                return False, "cooling"
            # cooling period passed: one final attempt
            return True, ""

        return True, ""

    def record_success(self, domain: str) -> None:
        key = normalize(domain)
        if key in self._entries:
            del self._entries[key]
            self.dirty = True

    def record_failure(self, domain: str, today: date, error: str = "") -> None:
        key = normalize(domain)
        if not key:
            return
        entry = self._entries.get(key) or RegistryEntry()
        entry.fails += 1
        entry.last_try = today.isoformat()
        entry.last_error = (error or "")[:200]

        retry_day = _parse_day(entry.next_retry)
        if entry.status == STATUS_COOLING and retry_day is not None and today >= retry_day:
            # this failure was the one retry granted after the cooldown
            entry.status = STATUS_ABANDONED
            entry.next_retry = ""
        elif entry.fails >= MAX_FAILURES:
            entry.status = STATUS_COOLING
            entry.next_retry = (today + timedelta(days=COOLDOWN_DAYS)).isoformat()

        self._entries[key] = entry
        self.dirty = True

    def mark_saved(self) -> None:
        self.dirty = False

    def to_json(self) -> str:
        payload = {
            "version": 1,
            "updated": date.today().isoformat(),
            "max_failures": MAX_FAILURES,
            "cooldown_days": COOLDOWN_DAYS,
            "domains": {key: entry.to_dict() for key, entry in sorted(self._entries.items())},
        }
        return json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True)

    @classmethod
    def from_json(cls, content: str | None) -> AirportRegistry:
        if not content or not isinstance(content, str):
            return cls()
        try:
            data = json.loads(content)
        except Exception:
            return cls()
        if not isinstance(data, dict):
            return cls()
        raw = data.get("domains", data)
        if not isinstance(raw, dict):
            return cls()
        entries: dict[str, RegistryEntry] = {}
        for domain, item in raw.items():
            key = normalize(str(domain))
            if key:
                entries[key] = RegistryEntry.from_dict(item)
        return cls(entries)
