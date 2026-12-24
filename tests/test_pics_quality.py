from __future__ import annotations

import pytest

from pics_guard import PicsGuard


@pytest.mark.parametrize(
    ("valid", "expected_level", "expected_action"),
    [
        (95, "HEALTHY", "commit"),
        (70, "WARNING", "commit"),
        (30, "SUSPECT", "probe"),
        (5, "CRITICAL", "cooldown"),
    ],
)
def test_batch_quality_thresholds(empty_catalog, valid, expected_level, expected_action):
    guard = PicsGuard(clock=lambda: 1000.0, sleeper=lambda _s: None)
    decision = guard.evaluate_batch(
        {"requested": 100, "valid_names": valid}, operation="bootstrap"
    )
    assert decision["level"] == expected_level
    assert decision["action"] == expected_action


def test_small_batch_does_not_trigger_systemic_cooldown(empty_catalog):
    guard = PicsGuard(clock=lambda: 1000.0, sleeper=lambda _s: None)
    decision = guard.evaluate_batch(
        {"requested": 20, "valid_names": 0}, operation="compensation"
    )
    assert decision["level"] == "WARNING"
    assert decision["action"] == "commit"
    assert guard.state() != "COOLDOWN"


def test_probe_uses_health_sample_ratio_even_for_twenty_apps(empty_catalog):
    guard = PicsGuard(clock=lambda: 1000.0, sleeper=lambda _s: None)
    failed = guard.record_probe({"requested": 20, "valid_names": 0})
    assert failed["action"] == "cooldown"
    assert guard.state() == "COOLDOWN"
