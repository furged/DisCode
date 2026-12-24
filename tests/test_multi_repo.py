import pytest
import storage


def _chunk(name, vec_val=0.1):
    return {
        "type": "function",
        "name": name,
        "code": f"def {name}(): pass",
        "start_line": 1,
        "end_line": 1,
        "file_path": "a.py",
        "embedding": [vec_val] * storage.EMBEDDING_SIZE,
    }


def test_migration_and_multi_repo_scoping(tmp_path):
    db_path = str(tmp_path / "legacy.db")
    conn = storage.get_connection(db_path)
    try:
        # Simulate legacy table without repo column
        conn.execute(
            "CREATE TABLE chunks (id INTEGER PRIMARY KEY, type TEXT, name TEXT, code TEXT, start_line INTEGER, end_line INTEGER, file_path TEXT)"
        )
        conn.execute(
            f"CREATE VIRTUAL TABLE chunk_vectors USING vec0(chunk_id INTEGER PRIMARY KEY, embedding FLOAT[{storage.EMBEDDING_SIZE}])"
        )
        conn.commit()

        storage.init_db(conn)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(chunks)").fetchall()}
        assert "repo" in cols

        storage.replace_chunks(conn, [_chunk("r1_fn", 0.1)], repo="owner/r1", ref="main")
        storage.replace_chunks(conn, [_chunk("r2_fn", 0.9)], repo="owner/r2", ref="v1.0")
        storage.replace_chunks(conn, [_chunk("r3_fn", 0.5)], repo="owner/r3", ref="deadbeef")

        # 4th repo should fail
        with pytest.raises(ValueError):
            storage.replace_chunks(conn, [_chunk("r4_fn", 0.2)], repo="owner/r4", ref="main")

        # Scoped search for r2 should return r2_fn even though r1_fn is closer to 0.1
        res_r2 = storage.search_similar_chunks(conn, [0.1] * storage.EMBEDDING_SIZE, top_k=2, repo="owner/r2")
        assert [r["name"] for r in res_r2] == ["r2_fn"]

        # Re-indexing r1 replaces only r1
        storage.replace_chunks(conn, [_chunk("r1_updated", 0.1)], repo="owner/r1", ref="main")
        repos = {r["repo"]: r for r in storage.list_repos(conn)}
        assert set(repos.keys()) == {"owner/r1", "owner/r2", "owner/r3"}
        assert repos["owner/r2"]["ref"] == "v1.0"

        # Remove r3 and verify 4th can now be added
        assert storage.remove_repo(conn, "owner/r3") == 1
        storage.replace_chunks(conn, [_chunk("r4_fn", 0.2)], repo="owner/r4", ref="main")
        repos = {r["repo"]: r for r in storage.list_repos(conn)}
        assert "owner/r4" in repos
        assert "owner/r3" not in repos
    finally:
        conn.close()
