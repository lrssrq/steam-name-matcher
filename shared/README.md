# Shared contract

This directory is the single source of truth shared by the Next.js proxy/UI and
the Flask API/tests.

- [`openapi.yaml`](openapi.yaml) — public `/api/*` routes and internal Python
  `/search*` routes, including auth, rate-limit headers, and error semantics.
- [`schemas/`](schemas/) — machine-checkable JSON Schema 2020-12 definitions.
- [`examples/`](examples/) — valid request/response examples used by
  `tests/test_contract.py`.

## Result semantics

| Field | Meaning |
|---|---|
| `original_query` | Trimmed line exactly as entered; the UI keeps showing it for manual correction. |
| `query_used` | Actual name that produced the chosen candidates (original, or price-stripped base). |
| `price` | Trailing price segment removed before matching, or `null`. |
| `match_type` | `exact` = one unique full-name/localized exact hit (green “精确”); `exact_ambiguous` = multiple exact hits (yellow “待复查”); `fuzzy` = fuzzy-only hit (yellow “待复查”); `none` = no candidates (red “未匹配”). |
| `match_basis` | `exact_name`, `exact_localized`, `fuzzy_name`, `fuzzy_localized`, or `none`; candidate objects carry the same basis plus matched language. |
| `candidates` | Ranked `{app_id, name, localized, score, match, match_basis, matched_language}`. Stable order: exact hits first by `app_id`, fuzzy by descending score then ascending `app_id`. |

Price removal happens only when all three conditions hold: `stripPrices=true`,
no full-name/localized exact hit exists, and one trailing price-like segment
can be removed. If the stripped title has an exact hit it beats any fuzzy hit
from the untouched line. With `stripPrices=false`, the original text is always
the query. A database error is HTTP 503 `database_error`; it is never a `none`
result and never triggers price removal.

## Batch identity, dedupe and cost

- The browser sends `{id, query, stripPrices}` per parsed line. IDs are stable
  across insertion/deletion and are unrelated to display order.
- The Next.js proxy and Python API both collapse identical
  `(trimmed query, stripPrices)` conditions. The repeated line IDs are fanned
  back out to separate results. Manual selection stays browser-side and keyed
  by line ID, never by condition or row index.
- The rate limiter charges the number of distinct conditions, per client
  source. A 100-line paste containing 20 distinct names costs 20, not 100.
  Limits reject before calling Python and return 429 + `Retry-After`; UI keeps
  already completed rows and manual choices.
