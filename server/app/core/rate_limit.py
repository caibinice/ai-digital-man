from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Literal

DEFAULT_RATE_LIMITS: dict[str, Any] = {
    "private_per_minute": 8,
    "private_per_hour": 60,
    "group_per_minute": 6,
    "group_per_hour": 40,
    "admin_exempt": False,
}

DEFAULT_ACCESS_POLICIES: dict[str, Any] = {
    "require_group_activation": True,
    "require_private_whitelist": False,
    "overrides": {},
}


def normalize_access_policies(raw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "require_group_activation": True,
        "require_private_whitelist": False,
        "overrides": {},
    }
    if not isinstance(raw, dict):
        return out
    if "require_group_activation" in raw:
        out["require_group_activation"] = bool(raw["require_group_activation"])
    if "require_private_whitelist" in raw:
        out["require_private_whitelist"] = bool(raw["require_private_whitelist"])
    raw_ov = raw.get("overrides")
    if isinstance(raw_ov, dict):
        cleaned_ov: dict[str, dict[str, Any]] = {}
        for acc_id, entry in raw_ov.items():
            if not isinstance(entry, dict):
                continue
            pm = entry.get("per_minute")
            ph = entry.get("per_hour")
            cleaned_ov[str(acc_id)] = {
                "approved": bool(entry.get("approved", False)),
                "blacklisted": bool(entry.get("blacklisted", False)),
                "blacklist_reason": str(entry.get("blacklist_reason") or "")[:120],
                "note": str(entry.get("note") or "")[:80],
                "per_minute": max(0, min(10000, int(pm))) if pm is not None and str(pm) != "" else None,
                "per_hour": max(0, min(50000, int(ph))) if ph is not None and str(ph) != "" else None,
                "group_proactive_enabled": bool(entry.get("group_proactive_enabled", False)),
            }
        out["overrides"] = cleaned_ov
    return out


def get_entity_override(policies: dict[str, Any], account_id: str) -> dict[str, Any]:
    ov = (policies.get("overrides") or {}).get(account_id)
    if isinstance(ov, dict):
        return ov
    return {
        "approved": False,
        "blacklisted": False,
        "blacklist_reason": "",
        "note": "",
        "per_minute": None,
        "per_hour": None,
        "group_proactive_enabled": False,
    }


def normalize_rate_limits(raw: Any) -> dict[str, Any]:
    cfg = dict(DEFAULT_RATE_LIMITS)
    if isinstance(raw, dict):
        for key in ("private_per_minute", "private_per_hour", "group_per_minute", "group_per_hour"):
            if key in raw and raw[key] is not None:
                try:
                    cfg[key] = max(0, min(10000, int(raw[key])))
                except (TypeError, ValueError):
                    pass
        if "admin_exempt" in raw:
            cfg["admin_exempt"] = bool(raw["admin_exempt"])
    return cfg


@dataclass(slots=True)
class RateLimitDecision:
    allowed: bool
    scope: Literal["private", "group"]
    window: Literal["none", "minute", "hour"] = "none"
    limit: int = 0
    retry_after_sec: int = 0
    should_send_soft_notice: bool = False
    message: str = ""


class SlidingWindowRateLimiter:
    """In-memory per-minute & per-hour sliding window limiter for private chats and QQ groups."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._last_notice: dict[str, float] = {}
        self.blocked_private_count: int = 0
        self.blocked_group_count: int = 0

    def reset(self) -> None:
        self._hits.clear()
        self._last_notice.clear()
        self.blocked_private_count = 0
        self.blocked_group_count = 0

    def get_stats(self) -> dict[str, int]:
        return {
            "blocked_private_count": self.blocked_private_count,
            "blocked_group_count": self.blocked_group_count,
            "active_buckets": len(self._hits),
        }

    def check_and_record(
        self,
        scope: Literal["private", "group"],
        bucket_id: str,
        raw_config: Any,
        is_admin: bool = False,
        override_per_minute: int | None = None,
        override_per_hour: int | None = None,
        now_mono: float | None = None,
    ) -> RateLimitDecision:
        cfg = normalize_rate_limits(raw_config)
        if (
            scope == "private"
            and is_admin
            and cfg["admin_exempt"]
            and override_per_minute is None
            and override_per_hour is None
        ):
            return RateLimitDecision(allowed=True, scope=scope)

        now = time.monotonic() if now_mono is None else now_mono
        key = f"{scope}:{bucket_id}"
        dq = self._hits.setdefault(key, deque())

        cutoff_hour = now - 3600.0
        while dq and dq[0] <= cutoff_hour:
            dq.popleft()

        cutoff_min = now - 60.0
        count_hour = len(dq)
        count_min = sum(1 for ts in dq if ts > cutoff_min)

        per_min = (
            int(override_per_minute)
            if override_per_minute is not None
            else int(cfg[f"{scope}_per_minute"])
        )
        per_hour = (
            int(override_per_hour)
            if override_per_hour is not None
            else int(cfg[f"{scope}_per_hour"])
        )

        if per_min > 0 and count_min >= per_min:
            oldest_min_ts = next((ts for ts in dq if ts > cutoff_min), now)
            retry_sec = max(1, int(60.0 - (now - oldest_min_ts)) + 1)
            return self._deny(scope, key, "minute", per_min, retry_sec, now)

        if per_hour > 0 and count_hour >= per_hour:
            oldest_hr_ts = dq[0] if dq else now
            retry_sec = max(1, int(3600.0 - (now - oldest_hr_ts)) + 1)
            return self._deny(scope, key, "hour", per_hour, retry_sec, now)

        dq.append(now)
        return RateLimitDecision(allowed=True, scope=scope)

    def _deny(
        self,
        scope: Literal["private", "group"],
        key: str,
        window: Literal["minute", "hour"],
        limit: int,
        retry_sec: int,
        now: float,
    ) -> RateLimitDecision:
        if scope == "group":
            self.blocked_group_count += 1
        else:
            self.blocked_private_count += 1

        last_n = self._last_notice.get(key, 0.0)
        should_notice = (now - last_n) >= 90.0
        if should_notice:
            self._last_notice[key] = now

        unit = "每分钟" if window == "minute" else "每小时"
        target = "群聊" if scope == "group" else "单人对话"
        msg = f"{target}触发限流保护（{unit}最多回复 {limit} 次），请约 {retry_sec} 秒后再试"
        return RateLimitDecision(
            allowed=False,
            scope=scope,
            window=window,
            limit=limit,
            retry_after_sec=retry_sec,
            should_send_soft_notice=should_notice,
            message=msg,
        )


rate_limiter = SlidingWindowRateLimiter()
