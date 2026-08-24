"""Seniority scoring (blueprint §8).

Deterministic, config-driven scorer that decides whether a job enters the
senior-only index. Every weight, keyword list, pattern, threshold and comp
floor comes from `backend/config/seniority.yaml` — nothing tunable lives in
this file. The only literals here are the year boundaries fixed by the
blueprint's signal definitions (§8.2), which describe what each configured
weight *means*, not how much it is worth.
"""

from __future__ import annotations

import re
from functools import cache

from app.core.config import seniority_config
from app.models import SeniorityResult

# Year boundaries from blueprint §8.2. These define the signals themselves
# (e.g. "explicit_min_years >= 7"); the weights attached to them are config.
EXPLICIT_HIGH_MIN_YEARS = 7  # explicit_years_high fires at min >= 7
WIDE_BAND_MIN_LOW = 5        # wide band: min in [5, 6] ...
WIDE_BAND_MIN_HIGH = 6
WIDE_BAND_MAX_FLOOR = 10     # ... and max >= 10
LOW_YEARS_CUTOFF = 5         # min < 5 with no wide band → hard disqualifier
MAX_SANE_YEARS = 50          # ignore absurd extractions ("99 years")

# Expected local currency per comp-floor country. The floors in config are
# "annual, local currency", so a posting quoting a *different* currency for
# that country cannot be compared against the floor and the signal is skipped.
_LOCAL_CURRENCY = {
    "US": "USD",
    "IN": "INR",
    "GB": "GBP",
    "DE": "EUR",
    "CA": "CAD",
    "AU": "AUD",
    "SG": "SGD",
    "NL": "EUR",
    "FR": "EUR",
    "PL": "PLN",
    "UA": "UAH",
    "JP": "JPY",
    "BR": "BRL",
}

# --- explicit years extraction ---------------------------------------------
#
# Candidates are gathered from all patterns and the earliest match in the text
# wins (priority breaks ties at the same offset). A bare "N years" only counts
# when tied to the word "experience" so that "founded 3 years ago" can never
# hard-disqualify a posting.
_RANGE_RE = re.compile(
    r"\b(\d{1,2})\s*(?:[-–—]|to)\s*(\d{1,2})\s*\+?\s*years?\b", re.IGNORECASE
)
_PLUS_RE = re.compile(r"\b(\d{1,2})\s*\+\s*years?\b", re.IGNORECASE)
_AT_LEAST_RE = re.compile(
    r"\b(?:at\s+least|minimum\s+of|minimum|min\.?|no\s+less\s+than)\s+(\d{1,2})\s*\+?\s*years?\b",
    re.IGNORECASE,
)
# "8 years of experience", "8 years relevant experience", up to three filler
# words between "years" and "experience".
_BARE_EXPERIENCE_RE = re.compile(
    r"\b(\d{1,2})\s*years?\s+(?:of\s+)?(?:[\w'/-]+\s+){0,3}?experience\b", re.IGNORECASE
)


def extract_explicit_years(text: str) -> tuple[int | None, int | None]:
    """Extract an explicitly stated experience requirement as (min, max).

    Handles "7+ years", "5-8 years", "5 to 20 years", "at least 6 years",
    "minimum of 5 years", "experience of 6+ years", "8 years of experience".
    Returns (None, None) when the text states no requirement.
    """
    if not text:
        return (None, None)

    # (start offset, tie-break priority, min, max)
    candidates: list[tuple[int, int, int, int | None]] = []

    for m in _RANGE_RE.finditer(text):
        lo, hi = int(m.group(1)), int(m.group(2))
        if 0 <= lo <= hi <= MAX_SANE_YEARS:
            candidates.append((m.start(), 0, lo, hi))
    for m in _PLUS_RE.finditer(text):
        lo = int(m.group(1))
        if 0 <= lo <= MAX_SANE_YEARS:
            candidates.append((m.start(), 1, lo, None))
    for m in _AT_LEAST_RE.finditer(text):
        lo = int(m.group(1))
        if 0 <= lo <= MAX_SANE_YEARS:
            candidates.append((m.start(), 2, lo, None))
    for m in _BARE_EXPERIENCE_RE.finditer(text):
        lo = int(m.group(1))
        if 0 <= lo <= MAX_SANE_YEARS:
            candidates.append((m.start(), 3, lo, None))

    if not candidates:
        return (None, None)
    candidates.sort(key=lambda c: (c[0], c[1]))
    _, _, lo, hi = candidates[0]
    return (lo, hi)


# --- pattern compilation ----------------------------------------------------
#
# Compiled patterns are cached keyed on the pattern strings themselves, so a
# config edit (or a test that swaps the config) is picked up without stale
# regexes and without recompiling on every call.


@cache
def _compile_regexes(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(p, re.IGNORECASE) for p in patterns)


@cache
def _compile_keywords(keywords: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    """Word-boundary regexes for title keywords, so "intern" cannot match
    inside "international" and "lead" cannot match inside "leadership".
    Multi-word keywords ("head of") tolerate any whitespace between words."""
    compiled = []
    for kw in keywords:
        parts = [re.escape(p) for p in kw.split()]
        compiled.append(re.compile(r"\b" + r"\s+".join(parts) + r"\b", re.IGNORECASE))
    return tuple(compiled)


def _any_keyword(title: str, keywords: list[str]) -> bool:
    return any(rx.search(title) for rx in _compile_keywords(tuple(keywords)))


def _any_pattern(text: str, patterns: list[str]) -> bool:
    return any(rx.search(text) for rx in _compile_regexes(tuple(patterns)))


# --- scoring ----------------------------------------------------------------


def score(
    title_normalized: str,
    description_text: str,
    comp_min: float | None,
    comp_currency: str | None,
    location_country: str | None,
) -> SeniorityResult:
    """Score one job's seniority. Signals and outcomes per blueprint §8.2-§8.3.

    Hard disqualifiers force REJECTED_NOT_SENIOR regardless of score. The
    positive score is still computed and returned for debuggability.
    """
    cfg = seniority_config()
    weights: dict = cfg["weights"]
    thresholds: dict = cfg["thresholds"]
    hard: dict = cfg.get("hard_disqualifiers", {})
    title_kw: dict = cfg["title_keywords"]

    title = (title_normalized or "").lower()
    text = description_text or ""

    explicit_min, explicit_max = extract_explicit_years(text)

    total = 0
    signals: list[str] = []
    disqualifiers: list[str] = []

    def fire(name: str) -> None:
        nonlocal total
        total += int(weights[name])
        signals.append(name)

    # -- hard disqualifiers (checked first; they override everything) --
    if hard.get("junior_title") and _any_keyword(title, title_kw.get("junior", [])):
        disqualifiers.append("junior_title")

    # A stated minimum under 5 years disqualifies unless the posting gives a
    # wide band (max >= 10), which signals flexibility rather than juniority.
    if (
        hard.get("low_explicit_years")
        and explicit_min is not None
        and explicit_min < LOW_YEARS_CUTOFF
        and not (explicit_max is not None and explicit_max >= WIDE_BAND_MAX_FLOOR)
    ):
        disqualifiers.append("low_explicit_years")

    # -- explicit years signals (mutually exclusive) --
    if explicit_min is not None and explicit_min >= EXPLICIT_HIGH_MIN_YEARS:
        fire("explicit_years_high")
    elif (
        explicit_min is not None
        and WIDE_BAND_MIN_LOW <= explicit_min <= WIDE_BAND_MIN_HIGH
        and explicit_max is not None
        and explicit_max >= WIDE_BAND_MAX_FLOOR
    ):
        fire("explicit_years_wide_band")

    # -- title tier: highest matching tier only, no stacking --
    for tier, weight_name in (
        ("executive", "title_executive"),
        ("director_staff", "title_director_staff"),
        ("senior_unqualified", "title_senior_unqualified"),
    ):
        if _any_keyword(title, title_kw.get(tier, [])):
            fire(weight_name)
            break

    # -- description signals --
    if _any_pattern(text, cfg.get("scope_patterns", [])):
        fire("scope_language")
    if _any_pattern(text, cfg.get("management_verb_patterns", [])):
        fire("management_verbs")

    # -- published compensation at/above the country's senior floor --
    floors: dict = cfg.get("senior_comp_floor", {})
    country = location_country.upper() if location_country else None
    if comp_min is not None and country in floors:
        expected_currency = _LOCAL_CURRENCY.get(country)
        # Floors are in local currency; a posting in another currency is not
        # comparable, so only fire when currency is unstated or matches.
        currency_ok = (
            comp_currency is None
            or expected_currency is None
            or comp_currency.upper() == expected_currency
        )
        if currency_ok and comp_min >= float(floors[country]):
            fire("senior_compensation")

    # -- outcome (blueprint §8.3) --
    if disqualifiers:
        outcome = "REJECTED_NOT_SENIOR"
        signals = [f"hard_disqualifier:{d}" for d in disqualifiers] + signals
    elif total >= int(thresholds["senior_high"]):
        # SENIOR_EXPLICIT only when stated years decided it (§8.3 + contract).
        outcome = "SENIOR_EXPLICIT" if "explicit_years_high" in signals else "SENIOR_INFERRED_HIGH"
    elif total >= int(thresholds["senior_medium"]):
        outcome = "SENIOR_INFERRED_MEDIUM"
    else:
        outcome = "SENIOR_UNCLEAR"

    return SeniorityResult(
        score=total,
        outcome=outcome,
        explicit_min_years=explicit_min,
        explicit_max_years=explicit_max,
        signals=signals,
    )
