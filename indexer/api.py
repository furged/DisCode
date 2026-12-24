from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator
from storage import get_connection, init_db, replace_chunks, has_indexed_chunks, list_repos, remove_repo
from retriever import retrieve, synthesize_answer, condense_question, RetrievalError
from walker import walk_repo_report
from chunker import chunk_file
from embedder import embed_chunks
from repo_source import resolve_repo_source_with_meta, parse_github_url, cleanup_temp_dir, RepoFetchError
import os
import sys
import threading
import time
import uuid

app = FastAPI(title="DisCode API")

# Wide open on purpose: this only ever runs on localhost for local dev
# (the frontend is opened as a plain HTML file, whose "file://" origin
# doesn't play nicely with a strict allowlist anyway). Do NOT ship this
# wide-open config if this API is ever deployed somewhere reachable
# from the internet — lock allow_origins down to the real frontend URL.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["POST", "GET"],
    allow_headers=["*"],
)

MAX_QUESTION_LENGTH = 500  # generous for a search question; guards against abuse/accidents

# In-memory job store for background indexing runs. This is fine for a
# local single-user dev tool - it resets on server restart, and there's
# no need for a real job queue (Celery/etc) at this scale. Keyed by a
# random job_id so the frontend can poll GET /api/index/{job_id}.
_index_jobs = {}
_index_jobs_lock = threading.Lock()
_active_index_lock = threading.Lock()

# Tracks the most recently *successfully* completed index, so the frontend
# can show "indexed: <repo>, N chunks" on page load without needing to have
# triggered that index itself in the current browser session.
_last_index_info = None
_last_index_lock = threading.Lock()


class IndexRequest(BaseModel):
    repo_path: str = Field(..., min_length=1)


class IndexJobStatus(BaseModel):
    status: str  # "fetching" | "walking" | "chunking" | "embedding" | "saving" | "done" | "error"
    total: int = 0
    processed: int = 0
    current_name: str | None = None
    failed: list[str] = []
    skipped_count: int = 0
    skipped: list[str] = []
    error: str | None = None
    source_label: str | None = None  # short human-readable name of what's being indexed


class LastIndexInfo(BaseModel):
    source_label: str
    chunk_count: int
    failed_count: int
    finished_at: float  # unix timestamp - frontend can render "2 min ago" itself


def _short_source_label(source):
    parsed = parse_github_url(source)
    if parsed:
        owner, repo, _, _ = parsed
        return f"{owner}/{repo}"
    return os.path.basename(os.path.normpath(os.path.abspath(source))) or source


def _run_indexing_job(job_id, source):
    """
    Runs the full fetch -> walk -> chunk -> embed -> save pipeline in a
    background thread, writing progress into _index_jobs[job_id] as it
    goes so GET /api/index/{job_id} has something live to report.
    `source` can be a local path OR a GitHub URL - resolve_repo_source
    handles telling those apart and downloading the latter.
    """
    global _last_index_info

    def set_status(**updates):
        with _index_jobs_lock:
            _index_jobs[job_id].update(updates)

    label = _short_source_label(source)
    set_status(source_label=label)
    repo_path = None

    try:
        set_status(status="fetching")
        try:
            repo_path, ref = resolve_repo_source_with_meta(source)
        except RepoFetchError as e:
            raise ValueError(str(e))

        if not os.path.isdir(repo_path):
            raise ValueError(f"'{source}' isn't a folder and isn't a GitHub link")

        set_status(status="walking")
        files, skipped = walk_repo_report(repo_path)
        set_status(
            skipped_count=len(skipped),
            skipped=[f"{s['relative_path']} ({s['reason']})" for s in skipped[:10]],
        )

        set_status(status="chunking")
        all_chunks = []
        for f in files:
            try:
                chunks = chunk_file(f["file_path"])
                rel_path = f["relative_path"].replace("\\", "/")
                for c in chunks:
                    c["file_path"] = rel_path
                all_chunks.extend(chunks)
            except Exception as e:
                print(f"Skipping chunking for {f['relative_path']}: {e}", file=sys.stderr)
        if not all_chunks:
            raise ValueError("No indexable chunks found in repository")
        set_status(total=len(all_chunks))

        set_status(status="embedding")

        def on_progress(processed, total, name):
            set_status(processed=processed, total=total, current_name=name)

        embedded_chunks, failed_chunks = embed_chunks(all_chunks, on_progress=on_progress)
        if not embedded_chunks:
            raise ValueError("Failed to embed any chunks; existing index was left untouched")

        set_status(status="saving")
        conn = get_connection()
        try:
            init_db(conn)
            replace_chunks(conn, embedded_chunks, repo=label, ref=ref)
        finally:
            conn.close()

        set_status(status="done", failed=failed_chunks, current_name=None)

        with _last_index_lock:
            _last_index_info = LastIndexInfo(
                source_label=label,
                chunk_count=len(embedded_chunks),
                failed_count=len(failed_chunks),
                finished_at=time.time(),
            )

    except Exception as e:
        set_status(status="error", error=str(e))
    finally:
        cleanup_temp_dir(repo_path)
        _active_index_lock.release()


@app.post("/api/index")
def start_indexing(request: IndexRequest):
    """
    Kicks off indexing a repo (local path OR GitHub URL) in the background
    and returns immediately with a job_id to poll. Indexing a real repo
    can take minutes (rate limited by the embedding API, and now
    potentially a repo download too), so this can't be a normal blocking
    request/response like /api/search. Path/URL validation happens inside
    the background job itself (see _run_indexing_job) so both cases behave
    consistently - reported through polling, not an instant 400.
    """
    if not _active_index_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="An indexing job is already running")

    source = request.repo_path.strip()

    job_id = str(uuid.uuid4())
    with _index_jobs_lock:
        _index_jobs[job_id] = {"status": "queued", "total": 0, "processed": 0,
                                "current_name": None, "failed": [],
                                "skipped_count": 0, "skipped": [],
                                "error": None, "source_label": None}

    try:
        thread = threading.Thread(target=_run_indexing_job, args=(job_id, source), daemon=True)
        thread.start()
    except Exception:
        _active_index_lock.release()
        raise

    return {"job_id": job_id}


@app.get("/api/index/{job_id}")
def get_index_status(job_id: str) -> IndexJobStatus:
    with _index_jobs_lock:
        job = _index_jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown job_id")
    return IndexJobStatus(**job)


@app.get("/api/status")
def get_status():
    """Returns info about the last successful index, or null if nothing's
    been indexed yet since the server started - lets the frontend show
    'indexed: owner/repo, 25 chunks' on load without polling a job."""
    with _last_index_lock:
        return _last_index_info


class HistoryTurn(BaseModel):
    question: str = Field(..., min_length=1, max_length=MAX_QUESTION_LENGTH)
    answer: str = Field(..., max_length=20000)


class SearchRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=MAX_QUESTION_LENGTH)
    history: list[HistoryTurn] = Field(default_factory=list, max_length=20)
    repo: str | None = None

    @field_validator("question")
    @classmethod
    def question_not_blank(cls, value):
        stripped = value.strip()
        if not stripped:
            raise ValueError("question can't be empty or just whitespace")
        return stripped


class CodeChunkResult(BaseModel):
    type: str
    name: str
    code: str
    file_path: str
    start_line: int
    end_line: int
    distance: float
    repo: str = ""


class SearchResponse(BaseModel):
    answer: str | None
    results: list[CodeChunkResult]
    was_corrected: bool
    final_query: str
    standalone_question: str | None = None


@app.post("/api/search")
def search(request: SearchRequest) -> SearchResponse:
    """
    Search the codebase for code relevant to a natural-language question,
    and synthesize an actual written answer from the retrieved code.
    """
    history_dicts = [{"question": t.question, "answer": t.answer} for t in request.history]
    standalone = condense_question(request.question, history_dicts)

    conn = get_connection()
    try:
        if not has_indexed_chunks(conn):
            raise HTTPException(status_code=409, detail="Nothing is indexed yet")
        outcome = retrieve(conn, standalone, top_k=3, repo=request.repo)
    except RetrievalError as e:
        raise HTTPException(status_code=503, detail=str(e))
    finally:
        conn.close()

    answer = synthesize_answer(request.question, outcome["results"], history=history_dicts)
    results = [CodeChunkResult(**r) for r in outcome["results"]]

    return SearchResponse(
        answer=answer,
        results=results,
        was_corrected=outcome["was_corrected"],
        final_query=outcome["final_query"],
        standalone_question=standalone if standalone != request.question else None,
    )


@app.get("/api/repos")
def get_repos():
    conn = get_connection()
    try:
        return list_repos(conn)
    finally:
        conn.close()


@app.delete("/api/repos/{repo:path}")
def delete_repo(repo: str):
    conn = get_connection()
    try:
        deleted = remove_repo(conn, repo)
    finally:
        conn.close()
    if deleted == 0:
        raise HTTPException(status_code=404, detail=f"Repo '{repo}' not found")
    return {"removed": repo, "deleted_chunks": deleted}


@app.get("/health")
def health():
    """Health check endpoint."""
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)