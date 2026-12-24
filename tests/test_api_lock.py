import threading
from fastapi.testclient import TestClient

import api


def test_single_index_job_lock_returns_409_when_busy(monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def slow_job(job_id, source):
        try:
            started.set()
            release.wait(timeout=5)
        finally:
            api._active_index_lock.release()

    monkeypatch.setattr(api, "_run_indexing_job", slow_job)
    client = TestClient(api.app)

    r1 = client.post("/api/index", json={"repo_path": "/some/repo"})
    assert r1.status_code == 200
    assert started.wait(timeout=2)

    r2 = client.post("/api/index", json={"repo_path": "/another/repo"})
    assert r2.status_code == 409

    release.set()
    # Wait for lock to be released by background thread
    assert api._active_index_lock.acquire(timeout=2)
    api._active_index_lock.release()
