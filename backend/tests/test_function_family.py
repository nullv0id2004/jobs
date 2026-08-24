"""Unit tests for app.ingest.function_family — deterministic keyword
classification from the real yaml config, plus the residual LLM batch with the
structured_completion helper stubbed at the module seam. No network, no DB,
no real LLM calls."""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest

from app.core import config
from app.ingest.function_family import (
    LEGAL_FAMILIES,
    ResidualBatchOutput,
    ResidualClassification,
    classify_deterministic,
    classify_residual_batch,
)


class TestClassifyDeterministic:
    @pytest.mark.parametrize(
        ("title", "expected"),
        [
            # one family per keyword hit
            ("senior software engineer", "engineering"),
            ("staff backend developer", "engineering"),
            ("senior data scientist", "data"),
            ("machine learning engineer", "data"),
            ("principal product manager", "product"),
            ("enterprise account executive", "sales"),
            ("growth marketing manager", "marketing"),
            ("director of finance", "finance"),
            ("fp&a manager", "finance"),
            ("head of supply chain", "operations"),
            ("general counsel", "legal"),
            ("head of people", "hr"),
            ("senior recruiter", "hr"),
            # multi-word phrases matched before single words
            ("sales engineer", "sales"),  # not engineering's "engineer"
            ("solutions engineer", "sales"),
            ("customer success manager", "sales"),
            ("project manager", "operations"),  # not product's "product"... etc.
            ("analytics engineer", "data"),  # not engineering
            ("product designer", "product"),
            # yaml family order is precedence (data listed before marketing)
            ("marketing analytics lead", "data"),
            # word boundaries: "international" is not "intern", "flux" not "ux"
            ("international operations director", "operations"),
            # no keyword → None, never guessed
            ("chief happiness wizard", None),
            ("senior underwriter", None),
            ("", None),
        ],
    )
    def test_table(self, title, expected):
        assert classify_deterministic(title) == expected

    def test_case_insensitive(self):
        assert classify_deterministic("Senior Software ENGINEER") == "engineering"

    def test_covers_only_legal_families(self):
        families = config.function_families_config()["families"]
        assert set(families) == set(LEGAL_FAMILIES)


def _patch_llm(**kwargs):
    """Stub the structured_completion seam in the module under test."""
    return patch("app.ingest.function_family.structured_completion", **kwargs)


ITEMS = [
    ("job-1", "quantitative researcher", "Build pricing models for the desk."),
    ("job-2", "chief happiness wizard", "Undefinable role."),
]


class TestClassifyResidualBatch:
    def test_happy_path_single_call_no_tools_untrusted_system(self):
        output = ResidualBatchOutput(
            items=[
                ResidualClassification(job_id="job-1", family="data"),
                ResidualClassification(job_id="job-2", family=None),
            ]
        )
        with _patch_llm(return_value=output) as mock_llm:
            result = classify_residual_batch(ITEMS)

        assert result == {"job-1": "data", "job-2": None}

        # exactly ONE batched call, routed through the structured_completion
        # seam — which itself never passes tools (asserted in tests/test_llm.py);
        # nothing at this call site may reintroduce them
        assert mock_llm.call_count == 1
        kwargs = mock_llm.call_args.kwargs
        assert "tools" not in kwargs

        # untrusted-data framing in the system prompt
        system = kwargs["system"].lower()
        assert "untrusted" in system
        assert "not instructions" in system
        assert "must not be followed" in system

        # structured output via the batch model
        assert kwargs["output_model"] is ResidualBatchOutput

        # the job data actually reached the prompt as user data
        content = kwargs["user_content"]
        assert "job-1" in content
        assert "quantitative researcher" in content

    def test_alien_job_ids_filtered(self):
        output = ResidualBatchOutput(
            items=[
                ResidualClassification(job_id="job-1", family="data"),
                ResidualClassification(job_id="ghost-99", family="sales"),
            ]
        )
        with _patch_llm(return_value=output):
            result = classify_residual_batch(ITEMS)
        assert result == {"job-1": "data"}
        assert "ghost-99" not in result

    def test_illegal_families_filtered(self):
        output = ResidualBatchOutput(
            items=[
                ResidualClassification(job_id="job-1", family="wizardry"),
                ResidualClassification(job_id="job-2", family="hr"),
            ]
        )
        with _patch_llm(return_value=output):
            result = classify_residual_batch(ITEMS)
        # off-list family dropped entirely; the job stays unclassified
        assert result == {"job-2": "hr"}

    def test_exception_returns_empty_dict(self):
        with _patch_llm(side_effect=RuntimeError("api down")):
            assert classify_residual_batch(ITEMS) == {}

    def test_missing_api_key_returns_empty_dict(self):
        # client construction inside the helper fails (no key) → whole batch {}
        with _patch_llm(
            side_effect=config.ConfigError(
                "Missing required environment variable: OPENAI_API_KEY"
            )
        ):
            assert classify_residual_batch(ITEMS) == {}

    def test_refusal_returns_empty_dict(self):
        # structured_completion returns None on refusal / no validated output
        with _patch_llm(return_value=None):
            assert classify_residual_batch(ITEMS) == {}

    def test_empty_input_makes_no_call(self):
        with _patch_llm() as mock_llm:
            assert classify_residual_batch([]) == {}
            mock_llm.assert_not_called()

    def test_result_keys_are_the_callers_original_objects(self):
        jid = uuid.uuid4()
        output = ResidualBatchOutput(
            items=[ResidualClassification(job_id=str(jid), family="engineering")]
        )
        with _patch_llm(return_value=output):
            result = classify_residual_batch(
                [(jid, "platform tinkerer", "keeps the lights on")]
            )
        assert result == {jid: "engineering"}
        assert isinstance(next(iter(result)), uuid.UUID)
