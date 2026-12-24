import asyncio
import os
import sys
import tempfile

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

INDEXER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "indexer"))


def _run_stdio_search(db_path, cwd_dir, question="how does foo work"):
    wrapper_code = (
        "import sys\n"
        f"sys.path.insert(0, {INDEXER_DIR!r})\n"
        "import storage, retriever, server\n"
        f"storage.DB_PATH = {db_path!r}\n"
        "storage.get_connection.__defaults__ = (storage.DB_PATH,)\n"
        "retriever.embed_query = lambda q: [0.1] * storage.EMBEDDING_SIZE\n"
        "server.server.run(transport='stdio')\n"
    )

    async def _call():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-c", wrapper_code],
            env={**os.environ, "GEMINI_API_KEY": "test"},
            cwd=cwd_dir,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool("search_codebase", {"question": question})

    return asyncio.run(_call())


def test_mcp_stdio_missing_tables_from_different_cwd(tmp_path):
    db_path = str(tmp_path / "empty.db")
    other_cwd = str(tmp_path / "other_cwd")
    os.makedirs(other_cwd, exist_ok=True)

    result = _run_stdio_search(db_path, other_cwd)
    assert result.is_error is False
    text = "".join(c.text for c in result.content if hasattr(c, "text"))
    assert "nothing is indexed" in text.lower()


def test_mcp_stdio_search_from_different_cwd(tmp_path):
    import storage

    db_path = str(tmp_path / "populated.db")
    other_cwd = str(tmp_path / "other_cwd")
    os.makedirs(other_cwd, exist_ok=True)

    conn = storage.get_connection(db_path)
    try:
        storage.init_db(conn)
        storage.save_chunks(
            conn,
            [
                {
                    "type": "function",
                    "name": "foo",
                    "code": "def foo():\n    return 42",
                    "start_line": 1,
                    "end_line": 2,
                    "file_path": "app.py",
                    "embedding": [0.1] * storage.EMBEDDING_SIZE,
                }
            ],
        )
    finally:
        conn.close()

    result = _run_stdio_search(db_path, other_cwd, question="what does foo return")
    assert result.is_error is False
    text = "".join(c.text for c in result.content if hasattr(c, "text"))
    assert "foo" in text
    assert "def foo():" in text
