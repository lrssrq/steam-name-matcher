"""Unified matching policy: exact names first, then one optional trailing price.

All callers (legacy single search and batch search) use this module, so price
detection, match classification and ranking cannot drift between endpoints.
"""
from __future__ import annotations

import re
from typing import Any

import config
import db

# A price-like suffix must be separated from the title for numeric/currency
# suffix forms.  A leading currency symbol may touch the title (Portal 2¥15),
# which is common in copy-pasted storefront text.
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?)"
_PREFIX_CURRENCY = r"(?:[¥￥$€£₩₹₽]|CNY|RMB|USD|EUR|GBP|JPY|CAD|AUD)"
_SUFFIX_CURRENCY = (
    r"(?:人民币|美元|欧元|英镑|日元|元|块|圆|RMB|CNY|USD|EUR|GBP|JPY|CAD|AUD|R)"
)
_PREFIX_PRICE = re.compile(
    rf"^(?P<stem>.+?)(?P<sep>\s*)(?P<price>{_PREFIX_CURRENCY}\s*{_NUMBER})\s*$",
    re.IGNORECASE,
)
_SUFFIX_PRICE = re.compile(
    rf"^(?P<stem>.+?)(?P<sep>\s+)(?P<price>{_NUMBER}(?:\s*{_SUFFIX_CURRENCY})?)\s*$",
    re.IGNORECASE,
)
_WHITESPACE = re.compile(r"\s+")
_ALNUM_OR_CJK = re.compile(r"[A-Za-z0-9\u3400-\u9fff]")


def _clean_price(price: str) -> str:
    return _WHITESPACE.sub(" ", price).strip()


def extract_trailing_price(query: str) -> tuple[str, str] | None:
    """Return (title_without_price, price_text), or None.

    Only one trailing segment is considered.  The caller must have already
    checked for a full-title exact match before invoking this: that is what
    keeps real trailing numbers such as Portal 2 / Cyberpunk 2077 intact.
    """
    text = _WHITESPACE.sub(" ", (query or "").strip())
    if not text:
        return None

    # Prefix-currency forms tolerate either a space or direct adjacency to the
    # title.  The number is mandatory, so ordinary titles are not consumed.
    # Try this before the numeric-suffix form so "Portal 2 ¥ 15" is not split
    # into stem "Portal 2 ¥" and a bare numeric "15".
    match = _PREFIX_PRICE.match(text)
    if match:
        stem = match.group("stem").strip()
        price = _clean_price(match.group("price"))
        # Reject a match that merely split inside an alphabetic currency code
        # without consuming a number adjacent to currency (e.g. "Game R 2" is
        # a price, "Game RMB" has no number and cannot match this regex).
        if stem and _ALNUM_OR_CJK.search(stem) and re.search(r"\d", price):
            return stem, price

    # Numeric/currency-suffix forms require whitespace before the price.
    match = _SUFFIX_PRICE.match(text)
    if match:
        stem = match.group("stem").strip()
        if stem and _ALNUM_OR_CJK.search(stem):
            return stem, _clean_price(match.group("price"))
    return None


def _base_outcome(
    original_query: str,
    query_used: str,
    price: str | None,
    strip_prices: bool,
) -> dict[str, Any]:
    return {
        "original_query": original_query,
        "query_used": query_used,
        "price": price,
        "strip_prices": strip_prices,
    }


def _finish(
    outcome: dict[str, Any],
    candidates: list[dict[str, Any]],
    *,
    exact: bool,
    limit: int,
) -> dict[str, Any]:
    if exact:
        exact_count = len(candidates)
        if exact_count == 1:
            match_type = "exact"
            review_required = False
        elif exact_count > 1:
            match_type = "exact_ambiguous"
            review_required = True
        else:
            match_type = "none"
            review_required = True
        match_basis = candidates[0]["match_basis"] if candidates else "none"
        outcome["exact_match_count"] = exact_count
    else:
        match_type = "fuzzy" if candidates else "none"
        review_required = True
        match_basis = candidates[0]["match_basis"] if candidates else "none"
        outcome["exact_match_count"] = 0

    outcome.update(
        {
            "match_type": match_type,
            "match_basis": match_basis,
            "review_required": review_required,
            "candidates": candidates[:limit],
        }
    )
    return outcome


def search_game(
    query: str,
    *,
    strip_prices: bool = False,
    limit: int | None = None,
    lang: str | None = None,
    conn=None,
) -> dict[str, Any]:
    """Match one original line and return a fully classified search outcome."""
    original = _WHITESPACE.sub(" ", (query or "").strip())
    if limit is None:
        limit = config.DEFAULT_CANDIDATE_LIMIT
    limit = max(1, min(int(limit), config.MAX_CANDIDATES))
    if not original:
        return _finish(
            _base_outcome("", "", None, bool(strip_prices)), [], exact=False, limit=limit
        )

    # 1. Full original/localized exact match always wins and keeps all digits.
    full_exact = db.find_exact_matches(original, lang=lang, conn=conn)
    if full_exact:
        return _finish(
            _base_outcome(original, original, None, bool(strip_prices)),
            full_exact,
            exact=True,
            limit=limit,
        )

    # Without price stripping, the original text is the only query.
    if not strip_prices:
        fuzzy = db.search_fuzzy(original, limit=limit, lang=lang, conn=conn)
        return _finish(
            _base_outcome(original, original, None, False),
            fuzzy,
            exact=False,
            limit=limit,
        )

    # 2. No exact match: try removing exactly one trailing price-like segment.
    stripped = extract_trailing_price(original)
    if stripped is None:
        fuzzy = db.search_fuzzy(original, limit=limit, lang=lang, conn=conn)
        return _finish(
            _base_outcome(original, original, None, True),
            fuzzy,
            exact=False,
            limit=limit,
        )
    base_query, price = stripped

    # A stripped exact match beats every fuzzy result from the unmodified line.
    base_exact = db.find_exact_matches(base_query, lang=lang, conn=conn)
    if base_exact:
        return _finish(
            _base_outcome(original, base_query, price, True),
            base_exact,
            exact=True,
            limit=limit,
        )

    base_fuzzy = db.search_fuzzy(base_query, limit=limit, lang=lang, conn=conn)
    if base_fuzzy:
        return _finish(
            _base_outcome(original, base_query, price, True),
            base_fuzzy,
            exact=False,
            limit=limit,
        )

    # 3. Stripping produced nothing.  Fall back to the untouched original so a
    # legitimate trailing number is not discarded simply because the base
    # title has no catalog entries.
    original_fuzzy = db.search_fuzzy(original, limit=limit, lang=lang, conn=conn)
    if original_fuzzy:
        return _finish(
            _base_outcome(original, original, None, True),
            original_fuzzy,
            exact=False,
            limit=limit,
        )
    return _finish(
        _base_outcome(original, base_query, price, True),
        [],
        exact=False,
        limit=limit,
    )
