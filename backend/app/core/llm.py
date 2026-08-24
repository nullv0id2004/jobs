"""LLM structured-output client (OpenAI). Every chat/parse call goes through
here so the provider, model name, and safety posture live in exactly one place
(mirrors app/core/embeddings.py for Voyage).

Provider note: the blueprint (§4) specifies Claude; the deployment uses an
OpenAI key at the owner's request, so the three LLM call sites (resume parse,
rerank, residual function-family classification) route through this module
instead of the Anthropic SDK. Same contract everywhere: the document content in
the user message is untrusted data, the call gets NO tools, and the output must
validate against the given Pydantic model or the caller degrades gracefully.
"""

from __future__ import annotations

from pydantic import BaseModel

from app.core import config


def structured_completion[T: BaseModel](
    system: str,
    user_content: str,
    output_model: type[T],
    max_output_tokens: int,
) -> T | None:
    """One structured-output call. Returns None when the model produced no
    schema-validated output (refusal or truncation) — callers must handle it.

    Deliberately no `tools` parameter: untrusted document text must never be
    able to trigger a tool call (blueprint §10/§11.3).
    """
    from openai import OpenAI

    client = OpenAI(api_key=config.env("OPENAI_API_KEY", required=True))
    kwargs: dict = {}
    # gpt-5-family models default to medium reasoning effort, which put the
    # rerank call at ~16s — far past the §2.3 <4s budget. Extraction and
    # ranking need no deep reasoning; "minimal" cuts the call to seconds.
    # Unset LLM_REASONING_EFFORT (empty string) to omit the parameter for
    # models that reject it.
    effort = config.env("LLM_REASONING_EFFORT", "minimal")
    if effort:
        kwargs["reasoning_effort"] = effort
    completion = client.chat.completions.parse(
        model=config.llm_model(),
        max_completion_tokens=max_output_tokens,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ],
        response_format=output_model,
        **kwargs,
    )
    if not completion.choices:
        return None
    message = completion.choices[0].message
    if getattr(message, "refusal", None):
        return None
    return message.parsed
