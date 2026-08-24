"""Unit tests for app.core.embeddings (voyageai fully mocked, no network)."""

from __future__ import annotations

import types

import pytest

from app.core import embeddings
from app.core.config import ConfigError


class FakeEmbedResult:
    def __init__(self, vectors):
        self.embeddings = vectors


class FakeVoyageClient:
    """Records every embed() call; returns a vector derived from each text's
    numeric suffix so ordering across batches is verifiable."""

    def __init__(self, api_key=None):
        self.api_key = api_key
        self.calls: list[dict] = []

    def embed(self, texts, model=None, input_type=None):
        self.calls.append(
            {"texts": list(texts), "model": model, "input_type": input_type}
        )
        return FakeEmbedResult([[float(t.rsplit("-", 1)[-1])] for t in texts])


@pytest.fixture
def fake_voyage(monkeypatch):
    """Install a fake voyageai module and a dummy API key; yields the list of
    clients the code under test constructed."""
    created: list[FakeVoyageClient] = []

    def factory(api_key=None):
        client = FakeVoyageClient(api_key=api_key)
        created.append(client)
        return client

    monkeypatch.setattr(embeddings, "voyageai", types.SimpleNamespace(Client=factory))
    monkeypatch.setenv("VOYAGE_API_KEY", "test-key-123")
    return created


def test_batches_of_at_most_128_preserving_order(fake_voyage, monkeypatch):
    monkeypatch.setenv("EMBEDDING_MODEL", "voyage-test-9")
    texts = [f"text-{i}" for i in range(300)]

    vectors = embeddings.embed_texts(texts, input_type="document")

    client = fake_voyage[0]
    assert [len(c["texts"]) for c in client.calls] == [128, 128, 44]
    # Order survives re-batching: vector i encodes text i's index.
    assert vectors == [[float(i)] for i in range(300)]
    # Every batch carried the configured model and the caller's input_type.
    assert all(c["model"] == "voyage-test-9" for c in client.calls)
    assert all(c["input_type"] == "document" for c in client.calls)


def test_single_small_batch_and_query_input_type(fake_voyage):
    vectors = embeddings.embed_texts(["profile-7"], input_type="query")
    client = fake_voyage[0]
    assert len(client.calls) == 1
    assert client.calls[0]["input_type"] == "query"
    assert vectors == [[7.0]]


def test_api_key_read_from_env(fake_voyage, monkeypatch):
    monkeypatch.setenv("VOYAGE_API_KEY", "another-key")
    embeddings.embed_texts(["doc-1"], input_type="document")
    assert fake_voyage[0].api_key == "another-key"


def test_missing_api_key_raises_config_error(fake_voyage, monkeypatch):
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    with pytest.raises(ConfigError):
        embeddings.embed_texts(["doc-1"], input_type="document")
    assert fake_voyage == []  # no client was constructed


def test_empty_input_returns_empty_without_client(fake_voyage):
    assert embeddings.embed_texts([], input_type="document") == []
    assert fake_voyage == []


def test_invalid_input_type_rejected(fake_voyage):
    with pytest.raises(ValueError):
        embeddings.embed_texts(["doc-1"], input_type="passage")
    assert fake_voyage == []
