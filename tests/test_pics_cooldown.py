from __future__ import annotations

import catalog
import db
from pics_guard import PicsGuard


def _guard(now):
    return PicsGuard(clock=lambda: now[0], sleeper=lambda seconds: now.__setitem__(0, now[0] + seconds))


def test_cooldown_backoff_caps_and_persists_across_restart(empty_catalog):
    now = [1000.0]
    guard = _guard(now)
    assert guard.enter_cooldown("first") == 300
    assert guard.enter_cooldown("second") == 600
    assert guard.enter_cooldown("third") == 1200
    assert guard.enter_cooldown("fourth") == 1800
    assert guard.enter_cooldown("fifth") == 1800
    assert db.get_state("pics_cooldown_count") == "5"
    now[0] += 1799
    restarted = _guard(now)
    assert restarted.is_cooldown_active() is True
    assert restarted.cooldown_remaining() == 1.0
    now[0] += 1
    assert restarted.is_cooldown_active() is False
    assert restarted.needs_probe() is True


def test_successful_probe_enters_recovery_and_needs_healthy_streak(empty_catalog):
    from conftest import SAMPLE_APPS

    catalog.bootstrap_base_catalog(lambda: [(app_id, name) for app_id, name, _ in SAMPLE_APPS])
    db.commit_pics_results(
        [{"app_id": app_id, "status": "complete", "pics_name": name, "names": {}}
         for app_id, name, _ in SAMPLE_APPS]
    )
    db.set_state("change_number", "100")
    now = [1000.0]
    guard = _guard(now)
    guard.enter_cooldown("test")
    now[0] += 301
    decision = guard.record_probe({"requested": 20, "valid_names": 20})
    assert decision["action"] == "recovering"
    assert guard.state() == "RECOVERING"
    assert guard.rate_factor() == 0.5
    diag = {"requested": 50, "valid_names": 50}
    assert guard.evaluate_batch(diag)["action"] == "commit"
    assert guard.state() == "RECOVERING"
    guard.evaluate_batch(diag)
    guard.evaluate_batch(diag)
    assert guard.state() == "NORMAL"
    assert db.get_state("pics_cooldown_count") == "0"
    assert guard.rate_factor() == 1.0


def test_failed_probe_enters_longer_cooldown(empty_catalog):
    now = [1000.0]
    guard = _guard(now)
    guard.enter_cooldown("first")
    now[0] += 301
    decision = guard.record_probe({"requested": 20, "valid_names": 0})
    assert decision["action"] == "cooldown"
    assert decision["cooldown_seconds"] == 600
    assert guard.state() == "COOLDOWN"
