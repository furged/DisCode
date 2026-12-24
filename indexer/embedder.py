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
EMBED_BATCH_SIZE = 100
TRANSIENT_ERRORS = (genai_errors.APIError, httpx.HTTPError, OSError)


class EmbeddingError(Exception):
    """Raised when embedding a chunk fails after all retries."""


def _embed_batch_with_retry(texts):
    """Calls Gemini embed_content for a batch of texts with retry-with-backoff."""
    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            result = client.models.embed_content(
                model="gemini-embedding-001",
                contents=texts,
            )
            return [e.values for e in result.embeddings]
        except TRANSIENT_ERRORS as e:
            last_error = e
            if attempt < MAX_RETRIES:
                wait = RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
                print(
                    f"Embedding call failed ({e}), retrying in {wait}s "
                    f"(attempt {attempt}/{MAX_RETRIES})...",
                    file=sys.stderr,
                )
                time.sleep(wait)

    raise EmbeddingError(f"Failed to embed batch after {MAX_RETRIES} attempts: {last_error}")


def _embed_with_retry(text):
    return _embed_batch_with_retry([text])[0]


def embed_chunk(chunk):
    """Clips embedded text to MAX_EMBED_CHARS while preserving full chunk["code"]."""
    chunk["embedding"] = _embed_with_retry(chunk["code"][:MAX_EMBED_CHARS])
    return chunk


def embed_chunks(chunks, on_progress=None):
    """
    Embeds chunks in batches of up to EMBED_BATCH_SIZE, isolating failures per batch
    and invoking on_progress(processed_count, total_count, last_chunk_name) per batch.
    """
    embedded = []
    failed = []
    total = len(chunks)

    for start in range(0, total, EMBED_BATCH_SIZE):
        batch = chunks[start : start + EMBED_BATCH_SIZE]
        processed = start + len(batch)
        texts = [c["code"][:MAX_EMBED_CHARS] for c in batch]
        print(f"Embedding batch {start + 1}-{processed}/{total}", file=sys.stderr)

        try:
            vectors = _embed_batch_with_retry(texts)
            if len(vectors) != len(batch):
                raise EmbeddingError(
                    f"Expected {len(batch)} embeddings, got {len(vectors)}"
                )
            for chunk, vec in zip(batch, vectors):
                chunk["embedding"] = vec
                embedded.append(chunk)
        except EmbeddingError as e:
            print(f"  Skipping batch {start + 1}-{processed}: {e}", file=sys.stderr)
            failed.extend(c["name"] for c in batch)

        if on_progress:
            on_progress(processed, total, batch[-1]["name"])

    if failed:
        print(
            f"\n{len(failed)} chunk(s) failed to embed and were skipped: {', '.join(failed)}",
            file=sys.stderr,
        )

    return embedded, failed