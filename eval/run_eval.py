import json
import os
import sys
import tempfile
import time

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INDEXER_DIR = os.path.join(ROOT_DIR, "indexer")
sys.path.insert(0, INDEXER_DIR)

from google.genai import errors as genai_errors  # noqa: E402
from google.genai import types as genai_types  # noqa: E402
import chunker  # noqa: E402
import embedder  # noqa: E402
import retriever  # noqa: E402
import storage  # noqa: E402
import walker  # noqa: E402


def _collect_repo_chunks(repo_dir, include_headers=False):
    files, _ = walker.walk_repo_report(repo_dir)
    chunks = []
    for f in files:
        rel = f["relative_path"].replace("\\", "/")
        if rel.startswith("venv/") or rel.startswith("node_modules/") or rel.startswith("tests/") or rel.startswith("eval/"):
            continue
        for c in chunker.chunk_file(f["file_path"]):
            c["file_path"] = rel
            if include_headers:
                c["embed_text"] = f"{c['type']} {c['name']} in {rel}\n{c['code']}"
            else:
                c["embed_text"] = c["code"]
            chunks.append(c)
    return chunks


def _embed_with_config(texts, task_type=None):
    vectors = []
    batch_size = 50
    for start in range(0, len(texts), batch_size):
        batch = [t[:embedder.MAX_EMBED_CHARS] for t in texts[start : start + batch_size]]
        kwargs = {"model": "gemini-embedding-001", "contents": batch}
        if task_type:
            kwargs["config"] = genai_types.EmbedContentConfig(task_type=task_type)
        for attempt in range(5):
            try:
                res = embedder.client.models.embed_content(**kwargs)
                vectors.extend(e.values for e in res.embeddings)
                break
            except genai_errors.APIError as e:
                if ("429" in str(e) or "RESOURCE_EXHAUSTED" in str(e)) and attempt < 4:
                    print(f"Rate limited, sleeping 35s: {str(e)[:120]}", file=sys.stderr, flush=True)
                    time.sleep(35)
                else:
                    raise
    return vectors


def _is_hit(result, item):
    file_match = any(result["file_path"].endswith(ef) for ef in item.get("expected_files", []))
    name_match = result["name"] in item.get("expected_names", [])
    return file_match and (not item.get("expected_names") or name_match)


def evaluate_mode(questions, repo_chunks, use_task_type=False):
    with tempfile.TemporaryDirectory(prefix="discode_eval_") as tmp_dir:
        db_path = os.path.join(tmp_dir, "eval.db")
        conn = storage.get_connection(db_path)
        try:
            storage.init_db(conn)
            for repo_name, chunks in repo_chunks.items():
                texts = [c["embed_text"] for c in chunks]
                vecs = _embed_with_config(
                    texts,
                    task_type="RETRIEVAL_DOCUMENT" if use_task_type else None,
                )
                ready = []
                for c, v in zip(chunks, vecs):
                    copy = dict(c)
                    copy["embedding"] = v
                    ready.append(copy)
                storage.replace_chunks(conn, ready, repo=repo_name)

            q_texts = [q["question"] for q in questions]
            q_vecs = _embed_with_config(
                q_texts,
                task_type="RETRIEVAL_QUERY" if use_task_type else None,
            )

            r1 = r3 = r5 = 0
            mrr_sum = 0.0
            top1_distances = []
            details = []

            for q, q_vec in zip(questions, q_vecs):
                results = storage.search_similar_chunks(conn, q_vec, top_k=5, repo=q["repo"])
                if results:
                    top1_distances.append(results[0]["distance"])

                rank = None
                for idx, res in enumerate(results, start=1):
                    if _is_hit(res, q):
                        rank = idx
                        break

                if rank is not None:
                    if rank <= 1:
                        r1 += 1
                    if rank <= 3:
                        r3 += 1
                    if rank <= 5:
                        r5 += 1
                    mrr_sum += 1.0 / rank

                details.append((q, results, rank))

            n = len(questions)
            return {
                "n": n,
                "recall@1": r1 / n,
                "recall@3": r3 / n,
                "recall@5": r5 / n,
                "mrr": mrr_sum / n,
                "distances": top1_distances,
                "details": details,
            }
        finally:
            conn.close()


def main():
    modes_arg = sys.argv[1] if len(sys.argv) > 1 else "baseline,contextual_headers,task_type,headers+task_type"
    requested_modes = {m.strip() for m in modes_arg.split(",") if m.strip()}

    with open(os.path.join(os.path.dirname(__file__), "questions.json"), "r", encoding="utf-8") as f:
        questions = json.load(f)

    repo_dirs = {
        "Pong-game": os.path.join(ROOT_DIR, "Pong-game"),
        "DisCode": ROOT_DIR,
    }

    for include_headers, use_task_type, label in [
        (False, False, "baseline"),
        (True, False, "contextual_headers"),
        (False, True, "task_type"),
        (True, True, "headers+task_type"),
    ]:
        if label not in requested_modes:
            continue
        repo_chunks = {
            name: _collect_repo_chunks(path, include_headers=include_headers)
            for name, path in repo_dirs.items()
        }
        metrics = evaluate_mode(questions, repo_chunks, use_task_type=use_task_type)
        dists = metrics["distances"]
        print(
            f"[{label}] N={metrics['n']} "
            f"R@1={metrics['recall@1']:.3f} R@3={metrics['recall@3']:.3f} "
            f"R@5={metrics['recall@5']:.3f} MRR={metrics['mrr']:.3f} "
            f"(top1 dist min={min(dists):.3f} median={sorted(dists)[len(dists)//2]:.3f} max={max(dists):.3f})",
            flush=True,
        )

        if label == "baseline":
            for thresh in (0.70, 0.75, 0.80, 0.85, 0.90):
                triggered = sum(1 for d in dists if d > thresh)
                print(f"  threshold={thresh:.2f} -> triggers rewrite on {triggered}/{len(dists)} queries", flush=True)

            print("\nFaithfulness spot-check (first 3 questions):", flush=True)
            for q, results, _ in metrics["details"][:3]:
                ans = retriever.synthesize_answer(q["question"], results[:3])
                print(f"  Q: {q['question']}", flush=True)
                print(f"  A: {ans}\n", flush=True)


if __name__ == "__main__":
    main()
