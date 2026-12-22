from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
SHARED = ROOT / "shared"
SCHEMAS = SHARED / "schemas"
EXAMPLES = SHARED / "examples"


def _resolve_pointer(document: Any, fragment: str) -> Any:
    target = document
    for part in fragment.lstrip("/").split("/"):
        if not part:
            continue
        key = part.replace("~1", "/").replace("~0", "~")
        target = target[key]
    return target


@lru_cache(maxsize=None)
def _resolved_document(path_string: str) -> Any:
    path = Path(path_string)
    document = json.loads(path.read_text(encoding="utf-8"))
    return _resolve_node(document, path)


def _resolve_node(node: Any, base_path: Path) -> Any:
    if isinstance(node, dict):
        if "$ref" in node:
            reference = node["$ref"]
            file_part, _, fragment = reference.partition("#")
            target_path = (base_path.parent / file_part).resolve() if file_part else base_path
            target_document = json.loads(target_path.read_text(encoding="utf-8"))
            target = _resolve_pointer(target_document, fragment) if fragment else target_document
            return _resolve_node(copy.deepcopy(target), target_path)
        return {key: _resolve_node(value, base_path) for key, value in node.items()}
    if isinstance(node, list):
        return [_resolve_node(item, base_path) for item in node]
    return node


def load_schema(name: str) -> dict:
    return _resolved_document(str((SCHEMAS / name).resolve()))


def load_example(name: str) -> Any:
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("example", "schema"),
    [
        ("single-search-portal-15r.json", "search-outcome.schema.json"),
        ("batch-request.json", "search-batch-request.schema.json"),
        ("batch-response.json", "search-batch-response.schema.json"),
        ("session.json", "session.schema.json"),
        ("error-rate-limited.json", "error.schema.json"),
    ],
)
def test_shared_examples_validate_against_shared_schemas(example, schema):
    validator = Draft202012Validator(load_schema(schema))
    validator.check_schema(load_schema(schema))
    validator.validate(load_example(example))


def test_openapi_declares_both_public_and_internal_search_surfaces():
    spec = yaml.safe_load((SHARED / "openapi.yaml").read_text(encoding="utf-8"))
    assert spec["openapi"] == "3.1.0"
    paths = spec["paths"]
    for path in (
        "/api/session",
        "/api/verify",
        "/api/search",
        "/api/search/batch",
        "/search",
        "/search/batch",
        "/ready",
        "/health",
    ):
        assert path in paths
    assert "SessionCookie" in spec["components"]["securitySchemes"]
    assert "InternalBearer" in spec["components"]["securitySchemes"]
    assert paths["/search"]["get"]["security"] == [{"InternalBearer": []}]
    assert paths["/search/batch"]["post"]["security"] == [{"InternalBearer": []}]
    assert paths["/search/batch"]["post"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"] == {"$ref": "#/components/schemas/InternalBatchResponse"}
    assert paths["/search"]["get"]["security"] == [{"InternalBearer": []}]
    # The public batch route must inherit the global session requirement and
    # must not override it with an empty security list.
    assert "security" not in paths["/api/search/batch"]["post"]
    assert spec["security"] == [{"SessionCookie": []}]


def test_real_flask_responses_match_the_shared_schemas(client, auth_headers):
    single = client.get(
        "/search",
        query_string={"q": "Portal 2 15r", "strip_prices": "true", "limit": 3},
        headers=auth_headers,
    )
    assert single.status_code == 200
    single_body = single.get_json()
    Draft202012Validator(load_schema("search-outcome.schema.json")).validate(single_body)
    assert single_body["price"] == "15r"
    assert single_body["candidates"][0]["app_id"] == 620

    request_example = load_example("batch-request.json")
    batch = client.post(
        "/search/batch", json=request_example, headers=auth_headers
    )
    assert batch.status_code == 200
    batch_body = batch.get_json()
    assert batch_body["unique_queries"] == 3
    assert [item["id"] for item in batch_body["results"]] == [
        "line-a",
        "line-b",
        "line-c",
        "line-d",
    ]
    batch_schema = load_schema("search-batch-response.schema.json")
    result_validator = Draft202012Validator(batch_schema["$defs"]["batchResult"])
    for result in batch_body["results"]:
        result_validator.validate(result)
    assert batch_body["results"][2]["match_type"] == "exact_ambiguous"
    assert batch_body["results"][3]["query_used"] == "Portal 2 15r"
