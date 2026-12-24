from embedder import client, EmbeddingError, MAX_RETRIES, RETRY_BACKOFF_SECONDS, TRANSIENT_ERRORS
from storage import search_similar_chunks
import sys
import time

# If the closest match's distance is above this number, we consider the
# retrieval "weak" and worth retrying with a better query.
# (This threshold was picked by eyeballing real results - lower distance
# is more similar. Tune this later once we have more real questions to test.)
DISTANCE_THRESHOLD = 0.85


class RetrievalError(Exception):
    """Raised when a search request can't be completed (e.g. the
    embedding API is down or exhausted its retries)."""


def embed_query(question):
    """
    Turns a plain-text question into an embedding, the same way we embed
    code chunks - so we can compare "meaning" between the question and
    the stored code.
    Raises RetrievalError if the API call fails after retries.
    """
    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            result = client.models.embed_content(
                model="gemini-embedding-001",
                contents=question,
            )
            return result.embeddings[0].values
        except TRANSIENT_ERRORS as e:
            last_error = e
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1)))

    raise RetrievalError(f"Couldn't embed the question after {MAX_RETRIES} attempts: {last_error}")


def rewrite_query(original_question):
    """
    Asks the LLM to rewrite a weak question into one more likely to match
    real code - e.g. adding likely function/variable names, rephrasing
    vague wording into more code-like terms.

    If the rewrite call fails, we don't want to blow up the whole search
    (the original results are still usable) - so this returns the
    original question unchanged and lets the caller proceed without
    self-correction.
    """
    prompt = f"""You are helping search a codebase using semantic search.
The following question got weak search results. Rewrite it as a short,
more specific search query that's more likely to match real code
(e.g. likely function names, technical terms). Reply with ONLY the
rewritten query, nothing else.

Original question: {original_question}"""

    try:
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        text = (response.text or "").strip()
        return text or original_question
    except TRANSIENT_ERRORS as e:
        print(f"Query rewrite failed, using original question instead: {e}", file=sys.stderr)
        return original_question
    except Exception as e:
        print(f"Query rewrite failed, using original question instead: {e}", file=sys.stderr)
        return original_question


MAX_CODE_CHARS_PER_CHUNK = 2000  # keep the synthesis prompt from ballooning on huge functions
MAX_HISTORY_TURNS = 6
MAX_HISTORY_ANSWER_CHARS = 1200


def _format_history(history):
    if not history:
        return ""
    lines = []
    for turn in history[-MAX_HISTORY_TURNS:]:
        q = turn["question"] if isinstance(turn, dict) else turn.question
        a = (turn["answer"] if isinstance(turn, dict) else turn.answer) or ""
        if len(a) > MAX_HISTORY_ANSWER_CHARS:
            a = a[:MAX_HISTORY_ANSWER_CHARS] + "..."
        lines.append(f"User: {q}\nAssistant: {a}")
    return "\n\n".join(lines)


def condense_question(question, history=None):
    """Rewrites a follow-up question into a standalone search query using recent history."""
    if not history:
        return question

    history_text = _format_history(history)
    prompt = f"""Given the conversation history and a follow-up question, rewrite the follow-up into a standalone search query that includes any needed context (such as function, class, or file names). Reply with ONLY the standalone question, nothing else.

Conversation history:
{history_text}

Follow-up question: {question}

Standalone question:"""

    try:
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        condensed = (response.text or "").strip()
        if not condensed or len(condensed) > 500:
            return question
        return condensed
    except TRANSIENT_ERRORS as e:
        print(f"Question condense failed, using original question: {e}", file=sys.stderr)
        return question
    except Exception as e:
        print(f"Question condense failed, using original question: {e}", file=sys.stderr)
        return question


def synthesize_answer(question, results, history=None):
    """
    Turns raw retrieved code chunks into an actual written answer to the
    user's question. Never raises: returns None on failure.
    """
    if not results:
        return None

    context_blocks = []
    for i, r in enumerate(results, start=1):
        code = r["code"]
        if len(code) > MAX_CODE_CHARS_PER_CHUNK:
            code = code[:MAX_CODE_CHARS_PER_CHUNK] + "\n... (truncated)"
        context_blocks.append(
            f"[{i}] {r['type']} {r['name']} ({r['file_path']}:{r['start_line']}-{r['end_line']})\n{code}"
        )

    history_block = ""
    if history:
        history_block = f"\nRecent conversation:\n{_format_history(history)}\n"

    prompt = f"""You are explaining a codebase to a developer who just asked a question about it.
Below are code and documentation chunks retrieved via semantic search that are likely relevant.
Write a short, direct explanation (2-4 sentences) of how the code answers
their question, referencing specific function/class names. If the
retrieved code only partially answers it, say so honestly instead of
guessing at behavior that isn't shown. Do not repeat the raw code back
verbatim - explain it.

Write in plain prose only - this renders as plain text in a terminal-style
UI, so do NOT use markdown formatting of any kind: no **bold**, no
numbered or bulleted lists, no headers, no backtick code spans. Just
normal sentences, the way you'd explain it out loud to a coworker.
{history_block}
Question: {question}

Retrieved code:
{chr(10).join(context_blocks)}

Answer:"""

    try:
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        text = (response.text or "").strip()
        return text or None
    except TRANSIENT_ERRORS as e:
        print(f"Answer synthesis failed, falling back to raw results only: {e}", file=sys.stderr)
        return None
    except Exception as e:
        print(f"Answer synthesis failed, falling back to raw results only: {e}", file=sys.stderr)
        return None


def retrieve(conn, question, top_k=5):
    """
    Given a plain-text question, finds the most relevant code chunks.
    If the first search comes back weak (nothing close enough in meaning),
    automatically rewrites the query and tries again once.

    Returns a dict with the results AND whether self-correction happened,
    so the UI can show that to the user later.

    Raises RetrievalError if the initial embedding call fails outright
    (there's nothing useful to return at that point) - callers (e.g. the
    API layer) should catch this and return a clean error to the user
    instead of a raw 500.
    """
    query_embedding = embed_query(question)  # raises RetrievalError on failure
    results = search_similar_chunks(conn, query_embedding, top_k=top_k)

    was_corrected = False
    used_query = question

    # Check if even the BEST result is too far away to be a real match.
    # (Also handles the empty-database case: no results at all counts
    # as "weak" and triggers a retry, which will also come back empty -
    # that's fine, the function still returns cleanly with results: [].)
    if not results or results[0]["distance"] > DISTANCE_THRESHOLD:
        rewritten = rewrite_query(question)
        if rewritten != question:  # rewrite_query only differs on success
            try:
                rewritten_embedding = embed_query(rewritten)
                retried_results = search_similar_chunks(conn, rewritten_embedding, top_k=top_k)

                # Only actually use the retry if it's genuinely better than the first attempt
                if retried_results and (not results or retried_results[0]["distance"] < results[0]["distance"]):
                    results = retried_results
                    was_corrected = True
                    used_query = rewritten
            except RetrievalError as e:
                # The original (weak) results are still better than nothing.
                print(f"Self-correction retry failed, keeping original results: {e}", file=sys.stderr)

    return {
        "results": results,
        "was_corrected": was_corrected,
        "final_query": used_query,
    }