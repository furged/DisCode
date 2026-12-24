from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

import embedder
import retriever


def test_embed_with_retry_handles_httpx_connect_error(monkeypatch):
    monkeypatch.setattr(embedder.time, "sleep", lambda _: None)
    mock_client = MagicMock()
    ok_resp = SimpleNamespace(embeddings=[SimpleNamespace(values=[0.25, 0.5])])
    mock_client.models.embed_content.side_effect = [
        httpx.ConnectError("connection failed"),
        ok_resp,
    ]
    monkeypatch.setattr(embedder, "client", mock_client)

    vec = embedder._embed_with_retry("hello")
    assert vec == [0.25, 0.5]
    assert mock_client.models.embed_content.call_count == 2


def test_embed_query_retries_on_httpx_connect_error(monkeypatch):
    monkeypatch.setattr(retriever.time, "sleep", lambda _: None)
    mock_client = MagicMock()
    ok_resp = SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1, 0.2])])
    mock_client.models.embed_content.side_effect = [
        httpx.ConnectError("network down"),
        ok_resp,
    ]
    monkeypatch.setattr(retriever, "client", mock_client)

    vec = retriever.embed_query("what does foo do")
    assert vec == [0.1, 0.2]
    assert mock_client.models.embed_content.call_count == 2


def test_rewrite_and_synthesize_never_raise(monkeypatch):
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = httpx.ConnectError("down")
    monkeypatch.setattr(retriever, "client", mock_client)

    assert retriever.rewrite_query("original") == "original"
    assert retriever.synthesize_answer("q", [{"type": "function", "name": "f", "file_path": "a.py", "start_line": 1, "end_line": 1, "code": "def f(): pass"}]) is None

    mock_client.models.generate_content.side_effect = RuntimeError("unexpected")
    assert retriever.rewrite_query("original") == "original"
    assert retriever.synthesize_answer("q", [{"type": "function", "name": "f", "file_path": "a.py", "start_line": 1, "end_line": 1, "code": "def f(): pass"}]) is None


def test_embed_chunks_batches_and_isolates_batch_failures(monkeypatch):
    monkeypatch.setattr(embedder.time, "sleep", lambda _: None)
    monkeypatch.setattr(embedder, "EMBED_BATCH_SIZE", 2)

    mock_client = MagicMock()
    mock_client.models.embed_content.side_effect = [
        SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1]), SimpleNamespace(values=[0.2])]),
        httpx.ConnectError("batch 2 failed"),
        httpx.ConnectError("batch 2 failed"),
        httpx.ConnectError("batch 2 failed"),
        SimpleNamespace(embeddings=[SimpleNamespace(values=[0.3])]),
    ]
    monkeypatch.setattr(embedder, "client", mock_client)

    chunks = [{"name": f"c{i}", "code": f"code {i}"} for i in range(5)]
    progress = []
    embedded, failed = embedder.embed_chunks(chunks, on_progress=lambda p, t, n: progress.append((p, t, n)))

    assert [c["name"] for c in embedded] == ["c0", "c1", "c4"]
    assert failed == ["c2", "c3"]
    assert progress == [(2, 5, "c1"), (4, 5, "c3"), (5, 5, "c4")]

