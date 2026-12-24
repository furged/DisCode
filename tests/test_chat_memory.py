from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

import api
import retriever
import storage


def test_condense_question_no_history_skips_llm(monkeypatch):
    mock_client = MagicMock()
    monkeypatch.setattr(retriever, "client", mock_client)
    assert retriever.condense_question("how does foo work", []) == "how does foo work"
    assert mock_client.models.generate_content.call_count == 0


def test_condense_question_clips_and_falls_back(monkeypatch):
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(text="what calls foo?")
    monkeypatch.setattr(retriever, "client", mock_client)

    history = [{"question": f"q{i}", "answer": "A" * 2000} for i in range(8)]
    out = retriever.condense_question("what calls it?", history)
    assert out == "what calls foo?"

    sent_prompt = mock_client.models.generate_content.call_args.kwargs["contents"]
    assert "q0" not in sent_prompt  # only last 6 used
    assert "q7" in sent_prompt
    assert "A" * 1201 not in sent_prompt

    # Over 500 chars -> falls back to original
    mock_client.models.generate_content.return_value = SimpleNamespace(text="x" * 501)
    assert retriever.condense_question("what calls it?", history) == "what calls it?"


def test_search_returns_409_on_fresh_db(tmp_path, monkeypatch):
    db_path = str(tmp_path / "fresh.db")
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    monkeypatch.setattr(api, "get_connection", lambda: storage.get_connection(db_path))

    client = TestClient(api.app)
    res = client.post("/api/search", json={"question": "hello"})
    assert res.status_code == 409
    assert res.json()["detail"] == "Nothing is indexed yet"


def test_search_with_history_returns_standalone_question(tmp_path, monkeypatch):
    db_path = str(tmp_path / "chat.db")
    conn = storage.get_connection(db_path)
    storage.init_db(conn)
    storage.replace_chunks(
        conn,
        [
            {
                "type": "function",
                "name": "foo",
                "code": "def foo(): return 1",
                "start_line": 1,
                "end_line": 1,
                "file_path": "a.py",
                "embedding": [0.1] * storage.EMBEDDING_SIZE,
            }
        ],
    )
    conn.close()

    monkeypatch.setattr(api, "get_connection", lambda: storage.get_connection(db_path))
    monkeypatch.setattr(api, "condense_question", lambda q, h: "what calls foo?")
    monkeypatch.setattr(
        api,
        "retrieve",
        lambda c, q, top_k=3, repo=None: {
            "results": [
                {
                    "type": "function",
                    "name": "foo",
                    "code": "def foo(): return 1",
                    "file_path": "a.py",
                    "start_line": 1,
                    "end_line": 1,
                    "distance": 0.1,
                }
            ],
            "was_corrected": False,
            "final_query": q,
        },
    )
    monkeypatch.setattr(api, "synthesize_answer", lambda q, r, history=None: "bar calls foo.")

    client = TestClient(api.app)
    res = client.post(
        "/api/search",
        json={
            "question": "what calls it?",
            "history": [{"question": "where is foo?", "answer": "in a.py"}],
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["standalone_question"] == "what calls foo?"
    assert body["answer"] == "bar calls foo."
