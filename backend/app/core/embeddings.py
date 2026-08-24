"""Voyage embedding client (blueprint §9). Every embedding call goes through here
so the model name and batching rules live in exactly one place."""

from __future__ import annotations

import time

import voyageai

from app.core import config

# Voyage caps a single embed request at 128 texts; larger inputs are chunked.
MAX_BATCH_SIZE = 128

# Rate-limit retry: free-tier keys run at 3 RPM / 10K TPM until a payment
# method propagates (takes minutes), and a nightly run can burst past RPM.
# Backoff long enough to ride out a 3 RPM window.
_MAX_ATTEMPTS = 6
_BACKOFF_SECONDS = 25.0


def _embed_batch_with_retry(client, batch, model: str, input_type: str):
    for attempt in range(_MAX_ATTEMPTS):
        try:
            return client.embed(batch, model=model, input_type=input_type)
        except voyageai.error.RateLimitError:
            if attempt == _MAX_ATTEMPTS - 1:
                raise
            time.sleep(_BACKOFF_SECONDS * (attempt + 1))
    raise AssertionError("unreachable")


def embed_texts(texts: list[str], input_type: str) -> list[list[float]]:
    """Embed ``texts`` with the configured Voyage model, preserving order.

    ``input_type`` is "document" for corpus jobs and "query" for candidate
    profiles — Voyage applies a different instruction prefix to each side, so
    the caller must say which side it is embedding.
    """
    if input_type not in ("document", "query"):
        raise ValueError(
            f"input_type must be 'document' or 'query', got {input_type!r}"
        )
    if not texts:
        return []

    client = voyageai.Client(api_key=config.env("VOYAGE_API_KEY", required=True))
    model = config.embedding_model()

    vectors: list[list[float]] = []
    for start in range(0, len(texts), MAX_BATCH_SIZE):
        batch = texts[start : start + MAX_BATCH_SIZE]
        result = _embed_batch_with_retry(client, batch, model, input_type)
        vectors.extend(result.embeddings)
    return vectors
