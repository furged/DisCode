# DisCode

**"what dis code sayin?"** - semantic search over a codebase, with actual written answers instead of raw grep-style output.

Ask a plain-English question about a codebase and get back a real explanation grounded in the actual code, plus the specific functions, classes, and documentation sections it is based on - not a hallucinated guess, and not just a dump of matching text.

## What it does

DisCode indexes up to 3 codebases (local folders or public GitHub repos), breaks them into meaningful chunks (whole functions, classes, methods, module blocks, and markdown heading sections), embeds those chunks for semantic search, and answers natural-language questions by retrieving the most relevant chunks and having an LLM explain them - with self-correcting retrieval that automatically rewrites a query if the first search comes back weak, plus stateless multi-turn chat memory.

It is usable three ways: a web frontend, a CLI, or an MCP server (so Claude Desktop or another MCP-compatible AI tool can index and query your codebases directly).

## Features

- **Multi-language code and docs chunking** - JavaScript, JSX, TypeScript, TSX, Python, Go, Rust, Java, Ruby, C, and C++ via tree-sitter, plus Markdown (`.md`, `.mdx`, `.markdown`) split by heading path (skipping YAML front matter, empty sections, and `#` inside code fences). Includes leading comments, decorators/exports, class splitting over 3500 chars into header + `Class.method`, and module chunks for uncovered top-level code.
- **Multi-repo index** - Stores up to 3 repositories in SQLite + `sqlite-vec` with transactional per-repo replacement (`replace_chunks`), scoped or cross-repo search, and repo removal.
- **Self-correcting retrieval & chat memory** - If the best match for a query is weak (`distance > 0.85`), the query is automatically rewritten and retried once, keeping the better result. Follow-up questions in `/api/search` are condensed using the last 6 turns before searching.
- **Synthesized answers** - Retrieved code and documentation chunks are explained in plain written prose referencing real function/class names.
- **Index a local path or a GitHub URL** - Accepts `github.com/owner/repo`, `http`/`https`, `www.`, SSH (`git@github.com:...`, `ssh://`), `/tree/<branch>[/subpath]`, and `/commit/<sha>`, downloading via `codeload.github.com` with a 150MB zip cap and 600MB unzipped cap.
- **Content-based junk filtering** - Skips generated filenames (`.min.`, `.bundle.`, `.pb.go`, `_pb2.py`, `.generated.`), generated header markers (`@generated`, `code generated`, `do not edit`, `auto-generated`), and code files with average line length > 200 over the first 16KB, with a 2MB hard cap (content checks skipped for docs).
- **Batched embeddings & resilient retries** - Embeds in batches of up to 100 chunks (clipping embedded text to 6000 chars while storing full code), with 3 attempts and 2s then 4s waits on `APIError`, `httpx.HTTPError`, or `OSError`, and per-batch failure isolation.
- **MCP server** - Exposes `index_repo`, `search_codebase` (raw chunks, scoped to `repo` or all, no synthesis), and `list_indexed_repos` over stdio using per-call SQLite connections and an absolute `DB_PATH` next to `storage.py`.
- **Terminal-styled web frontend** - A single self-contained HTML file (`discode-frontend.html`, no build step) with syntax-highlighted code, live indexing progress, skipped-file counts, and collapsible code references.

## Architecture

```
Walker -> Chunker -> Embedder -> Storage -> Retriever -> (MCP server / FastAPI backend)
```

1. **Walker** (`walker.py`) - Finds supported code and doc files (case-insensitive extensions), skips dependency/build folders (`node_modules`, `.git`, `dist`, `build`, `target`, `__pycache__`, `venv`, `vendor`, etc.), and runs content-based junk detection up to a 2MB hard cap.
2. **Chunker** (`chunker.py`) - Parses code with tree-sitter and Markdown by heading section, extracting whole functions, classes/methods, module chunks, and doc sections.
3. **Embedder** (`embedder.py`) - Sends batches of up to 100 chunks (clipped to 6000 chars) to Gemini's `gemini-embedding-001` (3072 dims) with 3 attempts (2s then 4s backoff) and per-batch failure isolation.
4. **Storage** (`storage.py`) - SQLite + `sqlite-vec` (`DB_PATH` next to `storage.py`), supporting multi-repo transactional `replace_chunks`, scoped KNN search, and repo management.
5. **Retriever** (`retriever.py`) - Condenses follow-up questions with chat history, embeds the query, searches for closest chunks, rewrites weak queries (`distance > 0.85`) via `gemini-2.5-flash`, and synthesizes plain-prose answers.
6. **Repo source resolver** (`repo_source.py`) - Resolves local folders or public GitHub URLs via `codeload.github.com` with size caps and safe temp dir cleanup.
7. **MCP server** (`server.py`) - Exposes `index_repo`, `search_codebase`, and `list_indexed_repos` over stdio, with stderr-only logging.
8. **API** (`api.py`) - FastAPI backend with single-job indexing lock, search with chat history, repo listing/removal, and job-status endpoints.
9. **Frontend** (`discode-frontend.html`) - Standalone HTML/CSS/JS page talking to the API.

No local model inference happens anywhere in this pipeline - every AI call goes through the Gemini API.

## Project structure

```
DisCode/
├── indexer/
│   ├── walker.py          # file discovery and junk filtering
│   ├── chunker.py         # tree-sitter code + markdown chunking
│   ├── embedder.py        # batched Gemini embeddings and retries
│   ├── storage.py         # SQLite + sqlite-vec multi-repo storage
│   ├── retriever.py       # search, condense, rewrite, synthesize
│   ├── repo_source.py     # local path / GitHub URL resolution
│   ├── run.py             # CLI: batch index a repo
│   ├── ask.py             # CLI: ask a question
│   ├── server.py          # MCP server (stdio)
│   └── api.py             # FastAPI backend
├── eval/
│   ├── questions.json     # 22 eval questions across DisCode and Pong-game
│   └── run_eval.py        # recall@1/@3/@5, MRR, and faithfulness harness
├── tests/                 # offline pytest suite (31 tests + 1 opt-in network test)
├── discode-frontend.html  # standalone web UI (no build step)
├── pytest.ini
├── requirements.txt
└── README.md
```

## Setup

**Requirements:** Python 3.12 specifically. `tree-sitter==0.21.3` is version-locked to `tree-sitter-languages==1.10.2` and does not work with Python 3.13+.

```bash
python -m venv venv
# Windows: venv\Scripts\Activate.ps1
# macOS/Linux: source venv/bin/activate

pip install -r requirements.txt
```

Create a `.env` file in the project root:

```
GEMINI_API_KEY=your_key_here
```

## Usage

### Option A - Web UI

```bash
cd indexer
python api.py
```

Open `discode-frontend.html` in a browser, paste a local path or a GitHub URL into the index panel, and ask questions once indexing finishes.

### Option B - CLI

```bash
cd indexer
python run.py /path/to/some/repo
python ask.py "how does the ball bounce"
```

### Option C - MCP server (Claude Desktop, etc.)

```bash
cd indexer
python server.py
```

Point your MCP client at this process over stdio to expose `index_repo`, `search_codebase`, and `list_indexed_repos`.

Example `claude_desktop_config.json` snippet:

```json
{
  "mcpServers": {
    "discode": {
      "command": "C:\\Users\\chiya\\OneDrive\\Desktop\\MyProjects\\DisCode\\venv\\Scripts\\python.exe",
      "args": [
        "C:\\Users\\chiya\\OneDrive\\Desktop\\MyProjects\\DisCode\\indexer\\server.py"
      ]
    }
  }
}
```

### API reference

| Endpoint | Method | Purpose |
|---|---|---|
| `/health` | GET | Liveness check |
| `/api/search` | POST | `{"question": "...", "history": [...], "repo": "..."}` -> synthesized answer + matched chunks (409 if empty) |
| `/api/index` | POST | `{"repo_path": "..."}` -> starts background indexing job (409 if a job is already running) |
| `/api/index/{job_id}` | GET | Poll indexing progress, `skipped_count`, and up to 10 `skipped` entries |
| `/api/status` | GET | Info about the most recently completed index |
| `/api/repos` | GET | List indexed repos with chunk counts, ref, and timestamp |
| `/api/repos/{repo}` | DELETE | Remove a repo and its chunks from the index |

## Evaluation

Evaluated with `eval/run_eval.py` across 22 questions over `DisCode` and `Pong-game`:

- **Baseline (raw chunk text)**: `Recall@1 = 0.591`, `Recall@3 = 0.727`, `Recall@5 = 0.773`, `MRR = 0.655` (top-1 distance min `0.606`, median `0.741`, max `0.861`).
- **Contextual headers (`type name in file_path` prepended)**: `Recall@1 = 0.545`, `Recall@3 = 0.682`, `Recall@5 = 0.818`, `MRR = 0.638` (lower R@1, R@3, and MRR than baseline, so raw chunk text was kept).
- **Threshold sweep on baseline**: `0.70` triggered rewrites on `17/22` queries, `0.75` on `9/22`, `0.80` on `3/22`, `0.85` on `2/22`, and `0.90` on `0/22`. `DISTANCE_THRESHOLD` remains `0.85`.

## Tests

Run the offline test suite (uses `GEMINI_API_KEY=test` and mocks network/API calls):

```bash
pytest -v
```

To include the opt-in GitHub download test:

```bash
RUN_NETWORK_TESTS=1 pytest -v
```

## Tuned parameters

- `DISTANCE_THRESHOLD = 0.85` (`retriever.py`) - above this, a result triggers query rewrite and retry
- `MAX_RETRIES = 3`, `RETRY_BACKOFF_SECONDS = 2` (`embedder.py`) - 3 attempts with 2s then 4s waits
- `EMBED_BATCH_SIZE = 100`, `MAX_EMBED_CHARS = 6000` (`embedder.py`)
- `MAX_FILE_SIZE_BYTES = 2 * 1024 * 1024` (`walker.py`) - 2MB hard cap; code files also checked for avg line length > 200 over first 16KB and generated names/headers
- `MAX_REPOS = 3` (`storage.py`)
- `MAX_QUESTION_LENGTH = 500` (`api.py`)

## Known limitations

- GitHub indexing only supports **public** repos (no auth flow for private repos)
- The indexing job store is in-memory and resets if the API server restarts mid-job
- The API has no auth and CORS is wide open (for local single-user dev use only)
- Free-tier Gemini API rate limits apply to embedding, query rewriting, and synthesis calls

## Tech stack

Python, FastAPI, tree-sitter (+ `tree-sitter-languages`), SQLite + `sqlite-vec`, Google Gemini API (`gemini-embedding-001` for embeddings, `gemini-2.5-flash` for query condensing, rewriting, and answer synthesis), MCP, and a dependency-free HTML/CSS/vanilla-JS frontend.
