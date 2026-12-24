import os
import sys
import time
import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors

load_dotenv()

api_key = os.getenv("GEMINI_API_KEY")
if not api_key:
    raise ValueError("GEMINI_API_KEY not found. Check your .env file.")

client = genai.Client(api_key=api_key)

MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 2  # doubles each retry: 2s, 4s, 8s
MAX_EMBED_CHARS = 6000
TRANSIENT_ERRORS = (genai_errors.APIError, httpx.HTTPError, OSError)


class EmbeddingError(Exception):
    """Raised when embedding a chunk fails after all retries."""


def _embed_with_retry(text):
    """
    Calls the Gemini embedding API with retry-with-backoff, since a
    single rate-limit hit or transient network error shouldn't kill an
    entire indexing run or a live search request.
    """
    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            result = client.models.embed_content(
                model="gemini-embedding-001",
                contents=text,
            )
            return result.embeddings[0].values
        except TRANSIENT_ERRORS as e:
            last_error = e
            if attempt < MAX_RETRIES:
                wait = RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
                print(f"Embedding call failed ({e}), retrying in {wait}s "
                      f"(attempt {attempt}/{MAX_RETRIES})...", file=sys.stderr)
                time.sleep(wait)

    raise EmbeddingError(f"Failed to embed text after {MAX_RETRIES} attempts: {last_error}")


def embed_chunk(chunk):
    """
    Clips embedded text to MAX_EMBED_CHARS while preserving full chunk["code"].
    """
    chunk["embedding"] = _embed_with_retry(chunk["code"][:MAX_EMBED_CHARS])
    return chunk


def embed_chunks(chunks, on_progress=None):
    """
    Embeds a whole list of chunks, one at a time.
    Prints progress so we can see it's actually working on a real repo.
    Skips (and reports) any chunk that fails after retries, instead of
    letting one bad chunk abort the whole indexing run.

    on_progress, if given, is called after each chunk attempt (success or
    fail) as on_progress(processed_count, total_count, chunk_name) - this
    is what lets the web API report live progress without duplicating this
    loop; the CLI just doesn't pass one and gets the old print-only behavior.
    """
    embedded = []
    failed = []
    for i, chunk in enumerate(chunks, start=1):
        print(f"Embedding {i}/{len(chunks)}: {chunk['name']} ({chunk['type']})", file=sys.stderr)
        try:
            embedded.append(embed_chunk(chunk))
        except EmbeddingError as e:
            print(f"  Skipping {chunk['name']}: {e}", file=sys.stderr)
            failed.append(chunk["name"])
        if on_progress:
            on_progress(i, len(chunks), chunk["name"])
        time.sleep(0.5)  # small pause to be gentle on free-tier rate limits

    if failed:
        print(f"\n{len(failed)} chunk(s) failed to embed and were skipped: {', '.join(failed)}", file=sys.stderr)

    return embedded, failed