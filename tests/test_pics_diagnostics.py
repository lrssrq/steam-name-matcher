from __future__ import annotations

import json
from types import SimpleNamespace

import config
from pics_diagnostics import record_batch
import steam_pics


def test_sanitized_diagnostics_exclude_secrets_buffers_and_limit_samples(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PICS_DIAGNOSTICS", True)
    log_path = tmp_path / "auto-created" / "logs" / "pics-diagnostics.jsonl"
    monkeypatch.setattr(config, "PICS_DIAGNOSTICS_FILE", str(log_path))
    monkeypatch.setattr(config, "PICS_DIAGNOSTIC_SAMPLE_SIZE", 2)
    diag = {
        "requested": 500,
        "valid_names": 1,
        "valid_ratio": 0.002,
        "empty_buffer": 499,
        "token": "SECRET-TOKEN",
        "buffer": b"raw protocol buffer",
        "samples": [
            {"appid": i, "buffer_len": 0, "classification": "empty_buffer", "token": "nope", "buffer": "secret"}
            for i in range(5)
        ],
    }
    record = record_batch(diag, operation="bootstrap", level="CRITICAL", action="cooldown", cooldown_seconds=300)
    assert len(record["samples"]) == 2
    assert "token" not in record and "buffer" not in record
    assert all("token" not in sample and "buffer" not in sample for sample in record["samples"])

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    stored = json.loads(lines[0])
    assert stored["requested"] == 500
    assert "SECRET-TOKEN" not in lines[0]
    assert "raw protocol buffer" not in lines[0]


def _gzip_name(name: str) -> bytes:
    return (
        '"appinfo"\n{\n\t"common"\n\t{\n\t\t"name"\t\t' + name + '\n\t}\n}\n\x00'
    ).encode()


def test_product_batch_classifies_raw_pics_responses():
    missing_name_vdf = b'"appinfo"\n{\n\t"common"\n\t{\n\t}\n}\n\x00'
    no_common_vdf = b'"appinfo"\n{\n}\n\x00'
    malformed_vdf = b'"appinfo"\n{\n"not-closed"\n\x00'

    entries = {
        10: (SimpleNamespace(appid=10, buffer=_gzip_name("Good"), size=100, sha=b"abc", missing_token=False, only_public=False), True),
        11: (None, False),
        12: (SimpleNamespace(appid=12, buffer=b"", size=100, sha=b"abc", missing_token=False, only_public=False), True),
        13: (SimpleNamespace(appid=13, buffer=b"", size=0, sha=b"", missing_token=True, only_public=False), True),
        14: (SimpleNamespace(appid=14, buffer=missing_name_vdf, size=100, sha=b"abc", missing_token=False, only_public=False), True),
        15: (SimpleNamespace(appid=15, buffer=no_common_vdf, size=100, sha=b"abc", missing_token=False, only_public=False), True),
        16: (SimpleNamespace(appid=16, buffer=malformed_vdf, size=100, sha=b"abc", missing_token=False, only_public=False), True),
    }
    # entry 11 is returned as unknown; entry 20 is cancelled/omitted.
    apps = [entry[0] for entry in entries.values() if entry[0] is not None]
    body = SimpleNamespace(
        apps=apps,
        unknown_appids=[11],
        response_pending=False,
        meta_data_only=False,
        http_host="",
        http_min_size=0,
    )

    class FakeClient:
        def get_access_tokens(self, app_ids):
            return {"apps": {}}

        def send_job(self, message):
            return 7

        def wait_event(self, job_id, timeout, raises):
            return [SimpleNamespace(body=body)]

    result = steam_pics.get_product_batch(
        FakeClient(), [10, 11, 12, 13, 14, 15, 16, 20]
    )
    classes = result["classifications"]
    assert classes[10] == "valid"
    assert classes[11] == "unknown_appid"
    assert classes[12] == "empty_buffer"
    assert classes[13] == "missing_token"
    assert classes[14] == "no_name"
    assert classes[15] == "no_common"
    assert classes[16] == "malformed_vdf"
    assert classes[20] == "omitted"
    assert result["apps"][10] == {"name": "Good", "names": {}}
    diag = result["diagnostics"]
    assert diag["requested"] == 8
    assert diag["valid_names"] == 1
    assert diag["omitted_appids"] == 1
    assert diag["unknown_appids"] == 1
    assert diag["empty_buffer"] == 1
    assert diag["missing_token"] == 1
    assert diag["malformed_vdf"] == 1
