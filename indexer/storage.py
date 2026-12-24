import os
import sqlite3
import json
import time
import sqlite_vec

EMBEDDING_SIZE = 3072
MAX_REPOS = 3
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "codebase.db")


def get_connection(db_path=DB_PATH):
    """
    Opens a connection to our SQLite database file and loads the sqlite-vec
    extension, which adds the ability to search by embedding similarity.
    """
    conn = sqlite3.connect(db_path)
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    return conn


def init_db(conn):
    """
    Creates the tables we need if they don't already exist, and migrates
    older databases to include the repo column and repos metadata table.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY,
            repo TEXT NOT NULL DEFAULT '',
            type TEXT,
            name TEXT,
            code TEXT,
            start_line INTEGER,
            end_line INTEGER,
            file_path TEXT
        )
    """)

    cols = {row[1] for row in conn.execute("PRAGMA table_info(chunks)").fetchall()}
    if "repo" not in cols:
        conn.execute("ALTER TABLE chunks ADD COLUMN repo TEXT NOT NULL DEFAULT ''")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_repo ON chunks(repo)")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS repos (
            repo TEXT PRIMARY KEY,
            ref TEXT,
            indexed_at REAL
        )
    """)

    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_vectors USING vec0("
        "chunk_id INTEGER PRIMARY KEY, "
        f"embedding FLOAT[{EMBEDDING_SIZE}])"
    )

    conn.commit()


def clear_chunks(conn):
    conn.execute("DELETE FROM chunk_vectors")
    conn.execute("DELETE FROM chunks")
    conn.execute("DELETE FROM repos")
    conn.commit()


def save_chunks(conn, chunks, repo=""):
    _insert_chunks(conn, chunks, repo=repo)
    conn.commit()


def _insert_chunks(conn, chunks, repo=""):
    for chunk in chunks:
        chunk_repo = chunk.get("repo", repo)
        cursor = conn.execute(
            """
            INSERT INTO chunks (repo, type, name, code, start_line, end_line, file_path)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chunk_repo,
                chunk["type"],
                chunk["name"],
                chunk["code"],
                chunk["start_line"],
                chunk["end_line"],
                chunk["file_path"],
            ),
        )
        chunk_id = cursor.lastrowid

        embedding_json = json.dumps(chunk["embedding"])
        conn.execute(
            "INSERT INTO chunk_vectors (chunk_id, embedding) VALUES (?, ?)",
            (chunk_id, embedding_json),
        )


def list_repos(conn):
    """Returns indexed repos with chunk counts, ref/sha, and indexed_at."""
    try:
        rows = conn.execute(
            """
            SELECT c.repo, COUNT(c.id) AS chunk_count, r.ref, r.indexed_at
            FROM chunks c
            LEFT JOIN repos r ON r.repo = c.repo
            GROUP BY c.repo
            ORDER BY COALESCE(r.indexed_at, 0) DESC, c.repo ASC
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    return [
        {
            "repo": row[0],
            "chunk_count": row[1],
            "ref": row[2],
            "indexed_at": row[3],
        }
        for row in rows
    ]


def remove_repo(conn, repo):
    """Removes all chunks, vectors, and metadata for one repo. Returns deleted chunk count."""
    try:
        cur = conn.execute("SELECT COUNT(*) FROM chunks WHERE repo = ?", (repo,))
        count = cur.fetchone()[0]
        conn.execute(
            "DELETE FROM chunk_vectors WHERE chunk_id IN (SELECT id FROM chunks WHERE repo = ?)",
            (repo,),
        )
        conn.execute("DELETE FROM chunks WHERE repo = ?", (repo,))
        conn.execute("DELETE FROM repos WHERE repo = ?", (repo,))
        conn.commit()
        return count
    except Exception:
        conn.rollback()
        raise


def replace_chunks(conn, chunks, repo=None, ref=None):
    """
    Replaces chunks for a single repo in one transaction, rolling back on any error.
    Enforces MAX_REPOS when adding a new repo.
    """
    target_repo = repo if repo is not None else (chunks[0].get("repo", "") if chunks else "")
    existing_repos = {
        row[0] for row in conn.execute("SELECT DISTINCT repo FROM chunks").fetchall()
    }
    if target_repo not in existing_repos and len(existing_repos) >= MAX_REPOS:
        raise ValueError(
            f"Maximum of {MAX_REPOS} indexed repos reached. Remove one before indexing '{target_repo}'."
        )

    try:
        conn.execute(
            "DELETE FROM chunk_vectors WHERE chunk_id IN (SELECT id FROM chunks WHERE repo = ?)",
            (target_repo,),
        )
        conn.execute("DELETE FROM chunks WHERE repo = ?", (target_repo,))
        _insert_chunks(conn, chunks, repo=target_repo)
        conn.execute(
            """
            INSERT INTO repos (repo, ref, indexed_at)
            VALUES (?, ?, ?)
            ON CONFLICT(repo) DO UPDATE SET
                ref = excluded.ref,
                indexed_at = excluded.indexed_at
            """,
            (target_repo, ref, time.time()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def search_similar_chunks(conn, query_embedding, top_k=5, repo=None):
    """
    Finds the top_k most similar chunks, optionally scoped to one repo.
    """
    query_json = json.dumps(query_embedding)

    if repo:
        total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        if total == 0:
            return []
        fetch_k = total
        rows = conn.execute(
            """
            SELECT chunks.name, chunks.type, chunks.code, chunks.file_path,
                   chunks.start_line, chunks.end_line, chunk_vectors.distance,
                   chunks.repo
            FROM chunk_vectors
            JOIN chunks ON chunks.id = chunk_vectors.chunk_id
            WHERE chunk_vectors.embedding MATCH ?
              AND k = ?
              AND chunks.repo = ?
            ORDER BY chunk_vectors.distance
            LIMIT ?
            """,
            (query_json, fetch_k, repo, top_k),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT chunks.name, chunks.type, chunks.code, chunks.file_path,
                   chunks.start_line, chunks.end_line, chunk_vectors.distance,
                   chunks.repo
            FROM chunk_vectors
            JOIN chunks ON chunks.id = chunk_vectors.chunk_id
            WHERE chunk_vectors.embedding MATCH ?
              AND k = ?
            ORDER BY chunk_vectors.distance
            """,
            (query_json, top_k),
        ).fetchall()

    results = []
    for row in rows:
        results.append({
            "name": row[0],
            "type": row[1],
            "code": row[2],
            "file_path": row[3],
            "start_line": row[4],
            "end_line": row[5],
            "distance": row[6],
            "repo": row[7],
        })
    return results


def has_indexed_chunks(conn):
    """Returns True if the chunks table exists and has at least one row."""
    try:
        row = conn.execute("SELECT 1 FROM chunks LIMIT 1").fetchone()
        return row is not None
    except sqlite3.OperationalError:
        return False