"""Unit tests for app.core.llm.structured_completion — the single seam every
LLM call (resume parse, rerank, residual classification) routes through.
openai.OpenAI is mocked at the openai module attribute (the import happens
lazily inside the function, so patching the module attribute is the seam);
no network, no real key.

The no-tools guarantee (blueprint §10/§11.3) is asserted HERE: because every
call site goes through this helper, proving the helper never passes `tools`
proves untrusted document text can never trigger a tool call."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from pydantic import BaseModel

from app.core import config
from app.core.llm import structured_completion


class DemoOutput(BaseModel):
    answer: str


def _completion(message):
    return MagicMock(choices=[MagicMock(message=message)])


def _call():
    return structured_completion(
        system="system prompt text",
        user_content="user content text",
        output_model=DemoOutput,
        max_output_tokens=123,
    )


@pytest.fixture(autouse=True)
def _api_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")


class TestStructuredCompletion:
    def test_happy_path_call_shape(self):
        parsed = DemoOutput(answer="42")
        with patch("openai.OpenAI") as mock_openai:
            parse = mock_openai.return_value.chat.completions.parse
            parse.return_value = _completion(MagicMock(refusal=None, parsed=parsed))
            result = _call()

        # happy path returns the schema-validated message.parsed instance
        assert result is parsed

        # client built with the key from the environment
        mock_openai.assert_called_once_with(api_key="test-key")

        # exactly one parse call, everything passed by keyword
        assert parse.call_count == 1
        assert parse.call_args.args == ()
        kwargs = parse.call_args.kwargs

        assert kwargs["model"] == config.llm_model()
        assert kwargs["max_completion_tokens"] == 123
        assert kwargs["messages"] == [
            {"role": "system", "content": "system prompt text"},
            {"role": "user", "content": "user content text"},
        ]
        assert kwargs["response_format"] is DemoOutput

        # §10/§11.3: untrusted text in the user message must never be able to
        # trigger a tool call — the helper must not pass tools at all, not
        # even tools=[].
        assert "tools" not in kwargs

    def test_refusal_returns_none(self):
        message = MagicMock(refusal="I can't help with that.", parsed=None)
        with patch("openai.OpenAI") as mock_openai:
            parse = mock_openai.return_value.chat.completions.parse
            parse.return_value = _completion(message)
            assert _call() is None

    def test_empty_choices_returns_none(self):
        with patch("openai.OpenAI") as mock_openai:
            parse = mock_openai.return_value.chat.completions.parse
            parse.return_value = MagicMock(choices=[])
            assert _call() is None
