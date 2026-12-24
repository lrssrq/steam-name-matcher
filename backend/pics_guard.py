"""Persistent PICS rate limiting, quality evaluation, cooldown, and recovery."""
from __future__ import annotations

import logging
import time

import gevent

import config
import db

logger = logging.getLogger(__name__)


class PicsGuard:
    def __init__(self, *, clock=None, sleeper=None):
        self._clock = clock or time.time
        self._sleep = sleeper or gevent.sleep

    def state(self) -> str:
        return db.get_state("pics_guard_state") or "NORMAL"

    def cooldown_remaining(self) -> float:
        try:
            until = float(db.get_state("pics_cooldown_until") or 0)
        except (TypeError, ValueError):
            until = 0.0
        return max(0.0, until - self._clock())

    def is_cooldown_active(self) -> bool:
        return self.state() == "COOLDOWN" and self.cooldown_remaining() > 0

    def needs_probe(self) -> bool:
        state = self.state()
        if state in ("SUSPECT", "PROBING"):
            return True
        return state == "COOLDOWN" and self.cooldown_remaining() <= 0

    def rate_factor(self) -> float:
        if self.state() == "RECOVERING":
            return float(config.PICS_RECOVERY_RATE_FACTOR)
        return 1.0

    def rate_interval(self, app_count: int, *, rate_factor: float | None = None) -> float:
        factor = self.rate_factor() if rate_factor is None else float(rate_factor)
        rate = max(1.0, float(config.PICS_APPIDS_PER_MINUTE) * factor)
        return max(
            float(config.PICS_MIN_REQUEST_INTERVAL_SECONDS),
            float(max(1, int(app_count))) * 60.0 / rate,
        )

    def reserve(self, app_count: int) -> float:
        """Wait for this request's rate slot and persist the next allowed time."""
        now = self._clock()
        try:
            next_allowed = float(db.get_state("pics_next_allowed_at") or 0)
        except (TypeError, ValueError):
            next_allowed = 0.0
        waited = max(0.0, next_allowed - now)
        if waited > 0:
            self._sleep(waited)
        now = self._clock()
        interval = self.rate_interval(app_count)
        db.set_state("pics_next_allowed_at", now + interval)
        return waited

    def _level_and_ratio(self, diag: dict, operation: str) -> tuple[str, float]:
        requested = int(diag.get("requested", 0) or 0)
        valid = int(diag.get("valid_names", 0) or 0)
        ratio = valid / requested if requested else 0.0
        if requested == 0:
            return "HEALTHY", ratio
        if operation == "probe":
            return ("HEALTHY" if ratio >= config.PICS_QUALITY_WARN_RATIO else "CRITICAL"), ratio
        if requested < config.PICS_QUALITY_MIN_BATCH_SIZE:
            return ("HEALTHY" if valid > 0 else "WARNING"), ratio
        if ratio >= config.PICS_QUALITY_WARN_RATIO:
            return "HEALTHY", ratio
        if ratio >= config.PICS_QUALITY_MIN_RATIO:
            return "WARNING", ratio
        if ratio >= config.PICS_QUALITY_CRITICAL_RATIO:
            return "SUSPECT", ratio
        return "CRITICAL", ratio

    def enter_cooldown(self, reason: str) -> float:
        try:
            count = int(db.get_state("pics_cooldown_count") or 0) + 1
        except ValueError:
            count = 1
        seconds = min(
            int(config.PICS_COOLDOWN_INITIAL_SECONDS) * (2 ** min(count - 1, 10)),
            int(config.PICS_COOLDOWN_MAX_SECONDS),
        )
        until = self._clock() + seconds
        db.set_states(
            {
                "pics_guard_state": "COOLDOWN",
                "pics_cooldown_count": str(count),
                "pics_cooldown_until": str(until),
                "pics_last_failure_reason": str(reason)[:300],
            }
        )
        logger.warning(
            "PICS cooldown entered count=%d seconds=%d reason=%s", count, seconds, reason
        )
        return float(seconds)

    def begin_probe(self) -> None:
        db.set_state("pics_guard_state", "PROBING")

    def record_probe(self, diag: dict) -> dict:
        level, ratio = self._level_and_ratio(diag, "probe")
        db.set_state("pics_last_valid_ratio", f"{ratio:.6f}")
        if level == "HEALTHY":
            db.set_states(
                {
                    "pics_guard_state": "RECOVERING",
                    "pics_cooldown_until": "0",
                    "pics_recovery_healthy_batches": "0",
                    "pics_last_success_at": str(self._clock()),
                }
            )
            return {"level": level, "action": "recovering", "ratio": ratio, "cooldown_seconds": 0}
        seconds = self.enter_cooldown("recovery probe failed")
        return {"level": "CRITICAL", "action": "cooldown", "ratio": ratio, "cooldown_seconds": seconds}

    def evaluate_batch(self, diag: dict, *, operation: str = "pics") -> dict:
        state = self.state()
        if state == "COOLDOWN":
            remaining = self.cooldown_remaining()
            if remaining > 0:
                return {
                    "level": "COOLDOWN",
                    "action": "wait",
                    "cooldown_seconds": remaining,
                    "ratio": float(db.get_state("pics_last_valid_ratio") or 0),
                }
            return {"level": "COOLDOWN", "action": "probe", "cooldown_seconds": 0, "ratio": 0.0}
        if state in ("SUSPECT", "PROBING"):
            return {"level": "SUSPECT", "action": "probe", "cooldown_seconds": 0, "ratio": 0.0}
        level, ratio = self._level_and_ratio(diag, operation)
        db.set_state("pics_last_valid_ratio", f"{ratio:.6f}")
        if level == "CRITICAL":
            seconds = self.enter_cooldown("PICS batch valid ratio below critical threshold")
            return {"level": level, "action": "cooldown", "ratio": ratio, "cooldown_seconds": seconds}
        if level == "SUSPECT":
            db.set_states(
                {
                    "pics_guard_state": "SUSPECT",
                    "pics_last_failure_reason": "PICS batch valid ratio suspect",
                }
            )
            return {"level": level, "action": "probe", "ratio": ratio, "cooldown_seconds": 0}

        # HEALTHY/WARNING batches may commit.  During recovery, count healthy
        # batches and return to NORMAL after the configured streak.
        state = self.state()
        if state == "RECOVERING":
            count = 0
            if level == "HEALTHY":
                try:
                    count = int(db.get_state("pics_recovery_healthy_batches") or 0) + 1
                except ValueError:
                    count = 1
                db.set_state("pics_recovery_healthy_batches", str(count))
            else:
                db.set_state("pics_recovery_healthy_batches", "0")
            if count >= config.PICS_RECOVERY_HEALTHY_BATCHES:
                db.set_states(
                    {
                        "pics_guard_state": "NORMAL",
                        "pics_recovery_healthy_batches": "0",
                        "pics_cooldown_count": "0",
                        "pics_cooldown_until": "0",
                    }
                )
        db.set_state("pics_last_success_at", str(self._clock()))
        return {"level": level, "action": "commit", "ratio": ratio, "cooldown_seconds": 0}


_guard: PicsGuard | None = None


def get_guard() -> PicsGuard:
    global _guard
    if _guard is None:
        _guard = PicsGuard()
    return _guard
