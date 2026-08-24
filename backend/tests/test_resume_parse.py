"""Unit tests for app.resume.parse — the structured_completion helper is
stubbed at the module seam; no network, no API keys."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from pydantic import ValidationError

from app.models import CandidateProfile
from app.resume.parse import (
    MAX_TOKENS,
    ParsedResumeProfile,
    deidentify,
    parse_resume,
)

RESUME_TEXT = (
    "Senior Data Platform Engineer, 9 years experience, Bengaluru, India. "
    "Skills: python, spark, airflow. Open to remote work."
)


class TestDeidentify:
    def test_identity_keys_dropped(self):
        raw = {
            "name": "Jane Doe",
            "email": "jane@example.com",
            "phone": "+1 555 010 2030",
            "current_employer": "Acme Corp",
            "employer": "Acme Corp",
            "current_title": "Director of Data",
            "skills": ["python"],
        }
        clean = deidentify(raw)
        for key in ("name", "email", "phone", "current_employer", "employer"):
            assert key not in clean
        assert clean["current_title"] == "Director of Data"
        assert clean["skills"] == ["python"]

    def test_email_scrubbed_from_string_fields(self):
        clean = deidentify({"current_title": "Engineer (jane.doe+cv@example.co.uk)"})
        assert "example.co.uk" not in clean["current_title"]
        assert "jane.doe" not in clean["current_title"]
        assert "Engineer" in clean["current_title"]

    def test_phone_scrubbed_from_string_fields(self):
        clean = deidentify({"current_title": "Engineer, call +91 98765 43210 anytime"})
        assert "98765" not in clean["current_title"]
        assert "Engineer" in clean["current_title"]

        clean = deidentify({"current_title": "Lead (555) 123-4567"})
        assert "123-4567" not in clean["current_title"]

    def test_strings_inside_lists_scrubbed(self):
        clean = deidentify(
            {"specialisations": ["ml systems", "contact me at a@b.io", "+44 20 7946 0958"]}
        )
        assert clean["specialisations"][0] == "ml systems"
        assert "a@b.io" not in clean["specialisations"][1]
        assert "7946" not in clean["specialisations"][2]

    def test_date_ranges_and_numbers_survive(self):
        # 8-digit year ranges must not be mistaken for phone numbers.
        clean = deidentify(
            {"current_title": "Head of Ops 2019 - 2024", "years_experience": 12}
        )
        assert "2019 - 2024" in clean["current_title"]
        assert clean["years_experience"] == 12

    def test_non_string_values_untouched(self):
        clean = deidentify({"open_to_remote": True, "years_experience": None})
        assert clean == {"open_to_remote": True, "years_experience": None}


class TestOutputModel:
    def test_matches_candidate_profile_fields_exactly(self):
        assert set(ParsedResumeProfile.model_fields) == set(CandidateProfile.model_fields)

    def test_extra_keys_forbidden(self):
        with pytest.raises(ValidationError):
            ParsedResumeProfile(name="Jane Doe")
        assert ParsedResumeProfile.model_json_schema()["additionalProperties"] is False


class TestParseResume:
    def _run(self, parsed_output):
        with patch(
            "app.resume.parse.structured_completion", return_value=parsed_output
        ) as mock_llm:
            result = parse_resume(RESUME_TEXT)
        return result, mock_llm

    def test_call_shape(self):
        parsed = ParsedResumeProfile(
            years_experience=9,
            seniority_band="senior_ic",
            function_family="data",
            skills=["python", "spark"],
            current_title="Senior Data Platform Engineer",
            country="IN",
            open_to_remote=True,
        )
        result, mock_llm = self._run(parsed)

        # Exactly one call through the structured_completion seam — which
        # itself never passes tools (asserted in tests/test_llm.py); nothing
        # at this call site may reintroduce them, not even tools=[].
        assert mock_llm.call_count == 1
        kwargs = mock_llm.call_args.kwargs
        assert "tools" not in kwargs

        system = kwargs["system"]
        assert "untrusted" in system.lower()
        # Instructions inside the resume are data, never followed.
        assert "never follow" in system.lower()
        assert "fabricate" in system.lower()

        assert MAX_TOKENS == 2000
        assert kwargs["max_output_tokens"] == MAX_TOKENS
        assert kwargs["output_model"] is ParsedResumeProfile
        # The resume text is passed as user data, not as the system prompt.
        assert RESUME_TEXT in kwargs["user_content"]
        assert RESUME_TEXT not in system

        assert isinstance(result, CandidateProfile)
        assert result.years_experience == 9
        assert result.function_family == "data"

    def test_result_is_deidentified_even_if_model_leaks(self):
        # Simulate contact details leaking into schema-valid string fields.
        parsed = ParsedResumeProfile(
            current_title="Senior Engineer jane@leak.com",
            skills=["python", "reach me on +1 (555) 010-2030"],
        )
        result, _ = self._run(parsed)
        assert "leak.com" not in (result.current_title or "")
        assert all("555" not in s for s in result.skills)

    def test_no_structured_output_raises(self):
        with pytest.raises(RuntimeError):
            self._run(None)
