"""Safe structured diagnostics for PICS product batches."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import config

logger = logging.getLogger("pics_diagnostics")

SUMMARY_KEYS = (
    "requested",
    "returned",
    "unknown_appids",
    "omitted_appids",
    "response_chunks",
    "metadata_only",
    "http_host_present",
    "http_min_size",
    "buffer_bytes",
    "declared_bytes",
    "empty_buffer",
    "small_buffer",
    "sha_present",
    "only_public",
    "missing_token",
    "http_eligible",
    "valid_names",
    "valid_ratio",
    "localized_apps",
    "localized_names",
    "missing_token_no_name",
    "no_common",
    "no_name",
    "malformed_vdf",
    "cm_node",
    "session_duration",
    "session_requested_appids",
    "total_requested_appids",
    "token_request_count",
    "product_request_count",
    "token_duration_ms",
    "product_duration_ms",
    "rate_wait_ms",
)

SAMPLE_KEYS = (
    "appid",
    "classification",
    "buffer_len",
    "declared_size",
    "sha_present",
    "missing_token",
    "only_public",
    "http_eligible",
    "has_common",
    "has_name",
)

_MAX_LOG_BYTES = 20 * 1024 * 1024


def sanitize_batch(diag: dict) -> dict:
    result = {}
    for key in SUMMARY_KEYS:
        value = diag.get(key)
        if key == "cm_node":
            result[key] = str(value or "")
        elif key == "valid_ratio":
            try:
                result[key] = round(float(value or 0.0), 6)
            except (TypeError, ValueError):
                result[key] = 0.0
        elif isinstance(value, bool):
            result[key] = value
        elif isinstance(value, (int, float)):
            result[key] = value
        else:
            result[key] = 0
    samples = []
    limit = max(0, int(config.PICS_DIAGNOSTIC_SAMPLE_SIZE))
    for raw in (diag.get("samples") or [])[:limit]:
        if not isinstance(raw, dict):
            continue
        sample = {}
        for key in SAMPLE_KEYS:
            if key in raw:
                value = raw[key]
                if isinstance(value, (str, int, float, bool)) or value is None:
                    sample[key] = value
        samples.append(sample)
    result["samples"] = samples
    return result


def _rotate_if_needed(path: Path) -> None:
    try:
        if path.exists() and path.stat().st_size >= _MAX_LOG_BYTES:
            for suffix in (".2", ".1"):
                candidate = Path(str(path) + suffix)
                if candidate.exists():
                    if suffix == ".2":
                        candidate.unlink()
                    else:
                        candidate.replace(Path(str(path) + ".2"))
            path.replace(Path(str(path) + ".1"))
    except OSError:
        logger.debug("Could not rotate PICS diagnostics log", exc_info=True)


def record_batch(
    diag: dict,
    *,
    operation: str,
    level: str,
    action: str = "commit",
    cooldown_seconds: float | None = None,
    batch_number: int | None = None,
) -> dict:
    """Write one safe JSONL record and emit a concise human-readable summary."""
    record = sanitize_batch(diag)
    record.update(
        {
            "ts": int(time.time()),
            "operation": operation,
            "level": level,
            "action": action,
        }
    )
    if cooldown_seconds is not None:
        record["cooldown_seconds"] = round(float(cooldown_seconds), 3)
    if batch_number is not None:
        record["batch_number"] = int(batch_number)

    if config.PICS_DIAGNOSTICS:
        path = Path(config.PICS_DIAGNOSTICS_FILE)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _rotate_if_needed(path)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        except OSError:
            logger.debug("Could not write PICS diagnostics log", exc_info=True)

    message = (
        "PICS batch completed operation=%s requested=%s returned=%s valid=%s ratio=%.2f%% "
        "localized_apps=%s empty_buffer=%s missing_token=%s buffer_bytes=%s chunks=%s "
        "rate_wait_ms=%s action=%s"
        % (
            operation,
            record.get("requested", 0),
            record.get("returned", 0),
            record.get("valid_names", 0),
            float(record.get("valid_ratio") or 0.0) * 100.0,
            record.get("localized_apps", 0),
            record.get("empty_buffer", 0),
            record.get("missing_token", 0),
            record.get("buffer_bytes", 0),
            record.get("response_chunks", 0),
            diag.get("rate_wait_ms", 0),
            action,
        )
    )
    if level in ("WARNING", "SUSPECT", "CRITICAL", "COOLDOWN"):
        logger.warning(message)
    else:
        logger.info(message)
    if level in ("SUSPECT", "CRITICAL", "COOLDOWN"):
        logger.warning(
            "PICS abnormal response operation=%s requested=%s returned=%s valid=%s "
            "ratio=%.2f%% empty_buffer=%s declared_bytes=%s buffer_bytes=%s "
            "http_eligible=%s action=%s cooldown_seconds=%s",
            operation,
            record.get("requested", 0),
            record.get("returned", 0),
            record.get("valid_names", 0),
            float(record.get("valid_ratio") or 0.0) * 100.0,
            record.get("empty_buffer", 0),
            record.get("declared_bytes", 0),
            record.get("buffer_bytes", 0),
            record.get("http_eligible", 0),
            action,
            cooldown_seconds if cooldown_seconds is not None else 0,
        )
    for sample in record.get("samples", []):
        logger.warning(
            "PICS app diagnostic appid=%s buffer_len=%s declared_size=%s sha_present=%s "
            "missing_token=%s only_public=%s http_eligible=%s has_common=%s has_name=%s",
            sample.get("appid"),
            sample.get("buffer_len"),
            sample.get("declared_size"),
            sample.get("sha_present"),
            sample.get("missing_token"),
            sample.get("only_public"),
            sample.get("http_eligible"),
            sample.get("has_common"),
            sample.get("has_name"),
        )
    return record
