from datetime import datetime, timezone
import os
import sqlite3
import sys
import threading

from mcp.server.mcpserver import MCPServer
from chunker import chunk_file
from embedder import embed_chunks
from repo_source import resolve_repo_source_with_meta, parse_github_url, cleanup_temp_dir, RepoFetchError
from retriever import retrieve
from storage import get_connection, init_db, replace_chunks, list_repos
from walker import walk_repo_report

server = MCPServer("codebase-explainer")
_mcp_index_lock = threading.Lock()


def _repo_id(source: str) -> str:
    parsed = parse_github_url(source)
    if parsed:
        return f"{parsed[0]}/{parsed[1]}"
    return os.path.basename(os.path.normpath(os.path.abspath(source))) or source


@server.tool()
def index_repo(source: str) -> str:
    """
    Index a local directory or public GitHub repository URL into DisCode.
    Replaces only that repo's existing chunks if already indexed.
    """
    if not _mcp_index_lock.acquire(blocking=False):
        return "Indexing is already in progress. Try again once the current job finishes."

    source = source.strip()
    repo_id = _repo_id(source)
    repo_path = None
    try:
        try:
            repo_path, ref = resolve_repo_source_with_meta(source)
        except RepoFetchError as e:
            return f"Failed to fetch {source}: {e}"

        if not os.path.isdir(repo_path):
            return f"'{source}' isn't a folder and isn't a GitHub link."

        files, skipped = walk_repo_report(repo_path)
        all_chunks = []
        for f in files:
            try:
                chunks = chunk_file(f["file_path"])
                rel_path = f["relative_path"].replace("\\", "/")
                for c in chunks:
                    c["file_path"] = rel_path
                all_chunks.extend(chunks)
            except Exception as e:
                print(f"Skipping {f['relative_path']}: {e}", file=sys.stderr)

        if not all_chunks:
            return f"No indexable chunks found in {source}."

        embedded, failed = embed_chunks(all_chunks)
        if not embedded:
            return f"Failed to embed any chunks from {source}; existing index was left untouched."

        conn = get_connection()
        try:
            init_db(conn)
            replace_chunks(conn, embedded, repo=repo_id, ref=ref)
        finally:
            conn.close()

        ref_label = ref or "local"
        return (
            f"Done indexing {repo_id} (ref: {ref_label}): "
            f"{len(embedded)} chunks saved, {len(failed)} failed, {len(skipped)} files skipped."
        )
    except Exception as e:
        return f"Indexing failed for {source}: {e}"
    finally:
        cleanup_temp_dir(repo_path)
        _mcp_index_lock.release()


@server.tool()
def search_codebase(question: str, repo: str | None = None, top_k: int = 3) -> str:
    """
    Search indexed code and documentation chunks relevant to a question.
    Optionally scope to a specific repo name. Returns raw chunks with
    repo-relative paths, line ranges, and distances.
    """
    conn = get_connection()
    try:
        outcome = retrieve(conn, question, top_k=top_k, repo=repo)
    except sqlite3.OperationalError as e:
        if "no such table" in str(e).lower():
            return "Nothing is indexed yet. Run index_repo first."
        raise
    finally:
        conn.close()

    if not outcome["results"]:
        return "No matching code found."

    lines = []
    if outcome["was_corrected"]:
        lines.append(f"(Search was refined to: \"{outcome['final_query']}\")")

    for r in outcome["results"]:
        repo_prefix = f"[{r['repo']}] " if r.get("repo") else ""
        lines.append(
            f"{repo_prefix}[{r['type']}] {r['name']} "
            f"({r['file_path']}, lines {r['start_line']}-{r['end_line']}, "
            f"distance {r['distance']:.3f})"
        )
        lines.append(r["code"])
        lines.append("")

    return "\n".join(lines)


@server.tool()
def list_indexed_repos() -> str:
    """
    List all indexed repositories with chunk counts, ref/sha, and indexed_at timestamp.
    """
    conn = get_connection()
    try:
        repos = list_repos(conn)
    finally:
        conn.close()

    if not repos:
        return "No repositories indexed yet."

    lines = []
    for r in repos:
        ts = r["indexed_at"]
        ts_str = (
            datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if ts
            else "unknown"
        )
        ref_str = r["ref"] or "local"
        name = r["repo"] or "(default)"
        lines.append(f"{name}: {r['chunk_count']} chunks, ref={ref_str}, indexed_at={ts_str}")
    return "\n".join(lines)


if __name__ == "__main__":
    server.run(transport="stdio")
