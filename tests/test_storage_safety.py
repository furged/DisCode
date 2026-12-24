import pytest
import storage


def _chunk(name, embedding=None):
    return {
        "type": "function",
        "name": name,
        "code": f"def {name}(): pass",
        "start_line": 1,
        "end_line": 1,
        "file_path": "a.py",
        "embedding": embedding if embedding is not None else [0.1] * storage.EMBEDDING_SIZE,
    }


def test_replace_chunks_rolls_back_on_failure(tmp_path):
    db_path = str(tmp_path / "test.db")
    conn = storage.get_connection(db_path)
    try:
        storage.init_db(conn)
        storage.replace_chunks(conn, [_chunk("original_fn")])

        bad_chunks = [
            _chunk("good_new_fn"),
            {"type": "function", "name": "broken_fn", "code": "x", "start_line": 1, "end_line": 1, "file_path": "a.py"},
        ]
        with pytest.raises(KeyError):
            storage.replace_chunks(conn, bad_chunks)

        rows = conn.execute("SELECT name FROM chunks").fetchall()
        assert [r[0] for r in rows] == ["original_fn"]
        vec_rows = conn.execute("SELECT count(*) FROM chunk_vectors").fetchone()
        assert vec_rows[0] == 1
    finally:
        conn.close()
