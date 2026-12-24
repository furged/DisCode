import asyncio
import os
import sys

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

INDEXER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "indexer"))


def _run_stdio_session(db_path, cwd_dir, actions_fn):
    wrapper_code = (
        "import sys\n"
        f"sys.path.insert(0, {INDEXER_DIR!r})\n"
        "import storage, retriever, embedder, server\n"
        f"storage.DB_PATH = {db_path!r}\n"
        "storage.get_connection.__defaults__ = (storage.DB_PATH,)\n"
        "retriever.embed_query = lambda q: [0.1] * storage.EMBEDDING_SIZE\n"
        "embedder._embed_batch_with_retry = lambda texts: [[0.1] * storage.EMBEDDING_SIZE for _ in texts]\n"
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
                return await actions_fn(session)

    return asyncio.run(_call())


def test_mcp_stdio_missing_tables_from_different_cwd(tmp_path):
    db_path = str(tmp_path / "empty.db")
    other_cwd = str(tmp_path / "other_cwd")
    os.makedirs(other_cwd, exist_ok=True)

    async def _act(session):
        return await session.call_tool("search_codebase", {"question": "how does foo work"})

    result = _run_stdio_session(db_path, other_cwd, _act)
    assert result.is_error is False
    text = "".join(c.text for c in result.content if hasattr(c, "text"))
    assert "nothing is indexed" in text.lower()


def test_mcp_stdio_index_list_and_search_from_different_cwd(tmp_path):
    db_path = str(tmp_path / "populated.db")
    other_cwd = str(tmp_path / "other_cwd")
    repo_dir = tmp_path / "sample_repo"
    repo_dir.mkdir()
    (repo_dir / "app.py").write_text("def foo():\n    return 42\n", encoding="utf-8")
    os.makedirs(other_cwd, exist_ok=True)

    async def _act(session):
        idx_res = await session.call_tool("index_repo", {"source": str(repo_dir)})
        list_res = await session.call_tool("list_indexed_repos", {})
        search_res = await session.call_tool(
            "search_codebase",
            {"question": "what does foo return", "repo": "sample_repo", "top_k": 2},
        )
        return idx_res, list_res, search_res

    idx_res, list_res, search_res = _run_stdio_session(db_path, other_cwd, _act)

    assert idx_res.is_error is False
    idx_text = "".join(c.text for c in idx_res.content if hasattr(c, "text"))
    assert "Done indexing sample_repo" in idx_text

    assert list_res.is_error is False
    list_text = "".join(c.text for c in list_res.content if hasattr(c, "text"))
    assert "sample_repo:" in list_text
    assert "1 chunks" in list_text

    assert search_res.is_error is False
    search_text = "".join(c.text for c in search_res.content if hasattr(c, "text"))
    assert "[sample_repo]" in search_text
    assert "app.py" in search_text
    assert "def foo():" in search_text
