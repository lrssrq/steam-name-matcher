from __future__ import annotations

import sqlite3

import pytest

import matching


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Portal 2 15", ("Portal 2", "15")),
        ("Portal 2 15r", ("Portal 2", "15r")),
        ("Portal 2 15R", ("Portal 2", "15R")),
        ("Portal 2 ¥15", ("Portal 2", "¥15")),
        ("Portal 2 ￥15", ("Portal 2", "￥15")),
        ("Portal 2 ¥ 15", ("Portal 2", "¥ 15")),
        ("Portal 2 $15", ("Portal 2", "$15")),
        ("Portal 2 15元", ("Portal 2", "15元")),
        ("Portal 2 15 RMB", ("Portal 2", "15 RMB")),
        ("Portal 2 15.00 USD", ("Portal 2", "15.00 USD")),
        ("Portal 2 1,299.50", ("Portal 2", "1,299.50")),
        ("Portal 2￥15", ("Portal 2", "￥15")),
    ],
)
def test_extract_trailing_price_formats(query, expected):
    assert matching.extract_trailing_price(query) == expected


@pytest.mark.parametrize(
    "query",
    [
        "Portal 2 GOTY",
        "Portal215",
        "15",
        "Portal 2 Episode One",
    ],
)
def test_extract_trailing_price_rejects_non_price_suffixes(query):
    assert matching.extract_trailing_price(query) is None


@pytest.mark.parametrize(
    ("query", "expected_price"),
    [("Portal 2", None), ("Portal 2 15", "15"), ("Portal 2 15r", "15r")],
)
def test_portal_two_variants_keep_the_real_number(catalog, search_game, query, expected_price):
    result = search_game(query, strip_prices=True)

    assert result["match_type"] == "exact"
    assert result["review_required"] is False
    assert result["query_used"] == "Portal 2"
    assert result["price"] == expected_price
    assert result["match_basis"] == "exact_name"
    assert [candidate["app_id"] for candidate in result["candidates"]] == [620]


def test_price_mode_is_closed_by_default_and_original_text_is_preserved(catalog, search_game):
    result = search_game("Portal 2 15r", strip_prices=False)

    assert result["query_used"] == "Portal 2 15r"
    assert result["price"] is None
    assert result["match_type"] != "exact"
    assert result["match_type"] == "fuzzy"
    assert result["review_required"] is True


def test_closed_strip_mode_does_not_silently_strip_a_plain_numeric_suffix(catalog, search_game):
    result = search_game("Portal 2 15", strip_prices=False)

    assert result["query_used"] == "Portal 2 15"
    assert result["price"] is None
    assert result["match_type"] == "fuzzy"
    assert result["match_type"] != "exact"


@pytest.mark.parametrize(
    ("query", "app_id", "basis"),
    [
        ("Cyberpunk 2077", 1091500, "exact_name"),
        ("Cyberpunk 2077 199", 1091500, "exact_name"),
        ("The 100", 100, "exact_name"),
        ("传送门2", 620, "exact_localized"),
        ("赛博朋克 2077", 1091500, "exact_localized"),
        ("反恐精英2", 730, "exact_localized"),
        ("Counter Strike 2", 730, "exact_name"),
    ],
)
def test_full_name_and_localized_aliases_are_exact(catalog, search_game, query, app_id, basis):
    result = search_game(query, strip_prices=True)

    assert result["match_type"] == "exact"
    assert result["match_basis"] == basis
    assert [candidate["app_id"] for candidate in result["candidates"]] == [app_id]


def test_trailing_number_of_an_exact_title_is_not_stripped(catalog, search_game):
    result = search_game("Cyberpunk 2077", strip_prices=True)

    assert result["query_used"] == "Cyberpunk 2077"
    assert result["price"] is None
    assert result["candidates"][0]["app_id"] == 1091500


def test_same_exact_name_is_yellow_ambiguous_and_stably_sorted(catalog, search_game):
    first = search_game("Hades", strip_prices=True)
    second = search_game("Hades", strip_prices=True)

    assert first["match_type"] == "exact_ambiguous"
    assert first["review_required"] is True
    assert first["exact_match_count"] == 2
    assert [c["app_id"] for c in first["candidates"]] == [1100, 1101]
    assert [c["app_id"] for c in second["candidates"]] == [1100, 1101]


def test_exact_count_survives_candidate_limit(catalog, search_game):
    result = search_game("Hades", strip_prices=True, limit=1)

    assert result["match_type"] == "exact_ambiguous"
    assert result["exact_match_count"] == 2
    assert len(result["candidates"]) == 1


def test_fuzzy_match_is_always_marked_for_review(catalog, search_game):
    result = search_game("Port", strip_prices=False)

    assert result["match_type"] == "fuzzy"
    assert result["review_required"] is True
    assert result["match_basis"] == "fuzzy_name"
    assert [candidate["app_id"] for candidate in result["candidates"][:2]] == [400, 620]
    assert all(candidate["match"] == "fuzzy" for candidate in result["candidates"])


def test_stripped_exact_beats_original_fuzzy(catalog, search_game):
    result = search_game("Portal 2 15", strip_prices=True)

    assert result["match_type"] == "exact"
    assert result["query_used"] == "Portal 2"
    assert result["price"] == "15"
    assert result["candidates"][0]["app_id"] == 620


def test_fuzzy_after_stripping_uses_the_base_query(catalog, search_game):
    result = search_game("Port 15", strip_prices=True)

    assert result["match_type"] == "fuzzy"
    assert result["query_used"] == "Port"
    assert result["price"] == "15"
    assert 620 in [candidate["app_id"] for candidate in result["candidates"]]


def test_no_result_has_no_candidates(catalog, search_game):
    result = search_game("No Such Game 999", strip_prices=True)

    assert result["match_type"] == "none"
    assert result["candidates"] == []
    assert result["query_used"] == "No Such Game"
    assert result["price"] == "999"


def test_database_failure_is_raised_and_never_triggers_price_stripping(
    catalog, search_game, monkeypatch
):
    def fail_exact(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    def forbidden_strip(*args, **kwargs):
        raise AssertionError("price extraction must not run after a database error")

    monkeypatch.setattr(matching.db, "find_exact_matches", fail_exact)
    monkeypatch.setattr(matching, "extract_trailing_price", forbidden_strip)

    with pytest.raises(sqlite3.OperationalError):
        search_game("Portal 2 15r", strip_prices=True)


def test_fuzzy_database_failure_also_propagates(catalog, search_game, monkeypatch):
    monkeypatch.setattr(matching.db, "find_exact_matches", lambda *a, **k: [])

    def fail_fuzzy(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(matching.db, "search_fuzzy", fail_fuzzy)

    with pytest.raises(sqlite3.OperationalError):
        search_game("Portal", strip_prices=False)
