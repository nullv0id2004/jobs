"""Unit tests for app.ingest.seniority (blueprint §8, acceptance cases §16).

No network, no DB, no LLM. Uses the real backend/config/seniority.yaml because
the scorer must be driven by it; one test swaps the config in to prove the
weights are not hardcoded.
"""

from __future__ import annotations

import copy

import pytest

from app.core.config import seniority_config
from app.ingest import seniority
from app.ingest.seniority import extract_explicit_years, score
from app.models import INDEXABLE_OUTCOMES

CFG = seniority_config()
W = CFG["weights"]


# ---------------------------------------------------------------------------
# extract_explicit_years
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("You will need 7+ years of experience in backend systems.", (7, None)),
        ("We require 5-8 years of experience with Python.", (5, 8)),
        ("Candidates with 5 to 20 years in the field are welcome.", (5, 20)),
        ("At least 6 years working with distributed systems.", (6, None)),
        ("A minimum of 5 years in a quota-carrying role.", (5, None)),
        ("Prior experience of 6+ years in data engineering.", (6, None)),
        ("Minimum 4 years in consulting.", (4, None)),
        ("8 years of relevant experience required.", (8, None)),
        ("5–8 years of experience.", (5, 8)),  # en dash range
    ],
)
def test_extract_explicit_years_patterns(text, expected):
    assert extract_explicit_years(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "We build tools for modern finance teams.",
        "",
        # Bare year counts with no experience context must not extract:
        # "founded 3 years ago" would otherwise hard-disqualify senior roles.
        "Founded 3 years ago, we have grown to 200 people.",
        "Over the years we have shipped many products.",
    ],
)
def test_extract_explicit_years_absent(text):
    assert extract_explicit_years(text) == (None, None)


def test_extract_earliest_statement_wins():
    # The range appears first and should win over the later bare mention.
    text = "5-8 years of experience; ideally 10 years of leadership experience."
    assert extract_explicit_years(text) == (5, 8)


# ---------------------------------------------------------------------------
# hard disqualifiers (§16: never indexed regardless of the other side)
# ---------------------------------------------------------------------------


def test_three_plus_years_never_indexable_regardless_of_title():
    # Executive title AND scope language cannot rescue a stated "3+ years".
    result = score(
        "principal engineer",
        "You need 3+ years of experience. You will own the roadmap for our core product.",
        None,
        None,
        None,
    )
    assert result.outcome == "REJECTED_NOT_SENIOR"
    assert result.outcome not in INDEXABLE_OUTCOMES
    assert result.explicit_min_years == 3
    assert "hard_disqualifier:low_explicit_years" in result.signals


def test_graduate_title_rejected_regardless_of_description():
    result = score(
        "graduate analyst",
        "10+ years of experience. You will lead the team and have 8 direct reports.",
        None,
        None,
        None,
    )
    assert result.outcome == "REJECTED_NOT_SENIOR"
    assert result.outcome not in INDEXABLE_OUTCOMES
    assert "hard_disqualifier:junior_title" in result.signals


def test_low_years_with_wide_band_max_is_not_disqualified():
    # "3 to 15 years" reads as flexibility, not juniority: no hard disqualifier.
    result = score("engineering manager", "3 to 15 years of experience.", None, None, None)
    assert result.outcome != "REJECTED_NOT_SENIOR"
    assert result.explicit_min_years == 3
    assert result.explicit_max_years == 15


# ---------------------------------------------------------------------------
# acceptance: indexing decisions
# ---------------------------------------------------------------------------


def test_staff_title_plus_scope_language_is_indexed_without_years():
    result = score(
        "staff software engineer",
        "You will lead the team responsible for our platform and have 8 direct reports.",
        None,
        None,
        None,
    )
    assert result.explicit_min_years is None
    assert result.outcome in INDEXABLE_OUTCOMES
    assert "title_director_staff" in result.signals
    assert "scope_language" in result.signals
    assert result.score == W["title_director_staff"] + W["scope_language"]


def test_wide_band_five_to_twenty_years_accepted():
    result = score(
        "engineering manager",
        "5 to 20 years of experience. You will lead a team of backend engineers.",
        None,
        None,
        None,
    )
    assert result.explicit_min_years == 5
    assert result.explicit_max_years == 20
    assert "explicit_years_wide_band" in result.signals
    assert not any(s.startswith("hard_disqualifier") for s in result.signals)
    assert result.outcome in INDEXABLE_OUTCOMES


def test_six_plus_years_alone_is_not_a_hard_disqualifier():
    # 6 >= 5 so no disqualifier, but neither years weight fires (needs >= 7,
    # or a wide band with max >= 10); the job scores via its other signals.
    result = score("senior software engineer", "6+ years of experience required.", None, None, None)
    assert result.outcome != "REJECTED_NOT_SENIOR"
    assert "explicit_years_high" not in result.signals
    assert "explicit_years_wide_band" not in result.signals
    assert result.score == W["title_senior_unqualified"]

    # Same years statement with a stronger title reaches the index.
    stronger = score("director of data", "6+ years of experience required.", None, None, None)
    assert stronger.score == W["title_director_staff"]
    assert stronger.outcome == "SENIOR_INFERRED_MEDIUM"


def test_unqualified_senior_title_scores_weak():
    result = score("senior software engineer", "Write code. Ship features.", None, None, None)
    assert result.score == W["title_senior_unqualified"]
    assert result.score == 1
    assert result.outcome == "SENIOR_UNCLEAR"
    assert result.outcome not in INDEXABLE_OUTCOMES


def test_principal_with_scope_reaches_inferred_high():
    result = score(
        "principal engineer",
        "You will set the strategy for the data platform and mentor junior engineers.",
        None,
        None,
        None,
    )
    assert result.score >= CFG["thresholds"]["senior_high"]
    # Threshold reached without stated years → INFERRED_HIGH, never EXPLICIT.
    assert result.outcome == "SENIOR_INFERRED_HIGH"


def test_explicit_years_plus_senior_title_reaches_senior_explicit():
    result = score(
        "senior director, product",
        "10+ years of product management experience.",
        None,
        None,
        None,
    )
    assert result.explicit_min_years == 10
    assert "explicit_years_high" in result.signals
    assert result.score >= CFG["thresholds"]["senior_high"]
    assert result.outcome == "SENIOR_EXPLICIT"


# ---------------------------------------------------------------------------
# word-boundary safety
# ---------------------------------------------------------------------------


def test_international_does_not_trigger_intern_disqualifier():
    result = score("international sales director", "Own the strategy for the EMEA region.", None, None, None)
    assert result.outcome != "REJECTED_NOT_SENIOR"
    assert not any(s.startswith("hard_disqualifier") for s in result.signals)
    assert "title_director_staff" in result.signals


def test_internship_title_is_rejected():
    result = score("software engineering internship", "Great learning opportunity.", None, None, None)
    assert result.outcome == "REJECTED_NOT_SENIOR"


def test_leadership_does_not_match_lead_keyword():
    # "leadership" must not fire the "lead" director/staff keyword.
    result = score("leadership development specialist", "Run our training programs.", None, None, None)
    assert "title_director_staff" not in result.signals


def test_title_tier_no_stacking_highest_wins():
    # "senior staff engineer" matches director_staff ("senior staff", "staff")
    # and senior_unqualified ("senior") — only the highest tier may fire, once.
    result = score("senior staff engineer", "Build things.", None, None, None)
    assert result.signals == ["title_director_staff"]
    assert result.score == W["title_director_staff"]


# ---------------------------------------------------------------------------
# management verbs and compensation floor
# ---------------------------------------------------------------------------


def test_management_verbs_signal():
    result = score(
        "engineering manager",
        "You will hire and manage your team and run performance reviews for your reports.",
        None,
        None,
        None,
    )
    assert "management_verbs" in result.signals
    assert result.score == W["title_senior_unqualified"] + W["management_verbs"]


def test_comp_floor_fires_at_or_above_us_floor():
    result = score("director of platform engineering", "Great role.", 200000.0, "USD", "US")
    assert "senior_compensation" in result.signals
    assert result.score == W["title_director_staff"] + W["senior_compensation"]
    assert result.outcome == "SENIOR_INFERRED_MEDIUM"


def test_comp_floor_does_not_fire_below_floor():
    result = score("director of platform engineering", "Great role.", 150000.0, "USD", "US")
    assert "senior_compensation" not in result.signals


def test_comp_floor_skipped_on_currency_mismatch_or_missing_country():
    # INR salary against the US floor is not comparable.
    mismatched = score("director of engineering", "Role.", 200000.0, "INR", "US")
    assert "senior_compensation" not in mismatched.signals
    # No country → no floor to compare against.
    nowhere = score("director of engineering", "Role.", 200000.0, "USD", None)
    assert "senior_compensation" not in nowhere.signals


# ---------------------------------------------------------------------------
# config-driven behaviour (§16: weights editable without a code change)
# ---------------------------------------------------------------------------


def test_weights_come_from_config_not_code(monkeypatch):
    modified = copy.deepcopy(CFG)
    modified["weights"]["title_senior_unqualified"] = 7
    monkeypatch.setattr(seniority, "seniority_config", lambda: modified)

    result = score("senior software engineer", "Write code.", None, None, None)
    assert result.score == 7
    # 7 is below senior_high (8) but at/above senior_medium (4) → MEDIUM now.
    assert result.outcome == "SENIOR_INFERRED_MEDIUM"
