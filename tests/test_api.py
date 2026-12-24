import time
from fastapi.testclient import TestClient

import api
import retriever
import storage


def test_api_history_validation_and_503(tmp_path, monkeypatch):
    db_path = str(tmp_path / "api.db")
    conn = storage.get_connection(db_path)
    storage.init_db(conn)
    storage.replace_chunks(
        conn,
        [
            {
                "type": "function",
                "name": "fn",
                "code": "def fn(): pass",
                "start_line": 1,
                "end_line": 1,
                "file_path": "a.py",
                "embedding": [0.1] * storage.EMBEDDING_SIZE,
            }
        ],
        repo="r",
    )
    conn.close()

    monkeypatch.setattr(api, "get_connection", lambda: storage.get_connection(db_path))
    client = TestClient(api.app)

    # > 20 history items -> 422
    too_many = [{"question": f"q{i}", "answer": "a"} for i in range(21)]
    r_val = client.post("/api/search", json={"question": "test", "history": too_many})
    assert r_val.status_code == 422

    # RetrievalError -> 503
    def fail_retrieve(*args, **kwargs):
        raise retriever.RetrievalError("api down")

    monkeypatch.setattr(api, "retrieve", fail_retrieve)
    r_503 = client.post("/api/search", json={"question": "test"})
    assert r_503.status_code == 503


def test_api_job_lifecycle_and_old_index_kept_on_failure(tmp_path, monkeypatch):
    db_path = str(tmp_path / "jobs.db")
    monkeypatch.setattr(api, "get_connection", lambda: storage.get_connection(db_path))

    repo_dir = tmp_path / "myrepo"
    repo_dir.mkdir()
    (repo_dir / "main.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")

    monkeypatch.setattr(
        api,
        "embed_chunks",
        lambda chunks, on_progress=None: (
            [{**c, "embedding": [0.2] * storage.EMBEDDING_SIZE} for c in chunks],
            [],
        ),
    )

    client = TestClient(api.app)
    res = client.post("/api/index", json={"repo_path": str(repo_dir)})
    assert res.status_code == 200
    job_id = res.json()["job_id"]

    job = None
    for _ in range(50):
        poll = client.get(f"/api/index/{job_id}")
        assert poll.status_code == 200
        job = poll.json()
        if job["status"] in ("done", "error"):
            break
        time.sleep(0.05)

    assert job["status"] == "done"
    assert job["total"] == 1

    repos_res = client.get("/api/repos")
    assert repos_res.status_code == 200
    assert repos_res.json()[0]["repo"] == "myrepo"

    # Now fail a re-index (all embeddings fail) and verify old index is intact
    monkeypatch.setattr(
        api,
        "embed_chunks",
        lambda chunks, on_progress=None: ([], [c["name"] for c in chunks]),
    )
    res2 = client.post("/api/index", json={"repo_path": str(repo_dir)})
    assert res2.status_code == 200
    job_id2 = res2.json()["job_id"]

    job2 = None
    for _ in range(50):
        job2 = client.get(f"/api/index/{job_id2}").json()
        if job2["status"] in ("done", "error"):
            break
        time.sleep(0.05)

    assert job2["status"] == "error"

    conn = storage.get_connection(db_path)
    try:
        rows = conn.execute("SELECT name FROM chunks WHERE repo = 'myrepo'").fetchall()
        assert [r[0] for r in rows] == ["hello"]
    finally:
        conn.close()
