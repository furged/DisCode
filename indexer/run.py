import os
import sys
from walker import walk_repo
from chunker import chunk_file
from embedder import embed_chunks
from storage import get_connection, init_db, replace_chunks
from repo_source import resolve_repo_source, cleanup_temp_dir, RepoFetchError


def main():
    if len(sys.argv) < 2:
        print("Usage: python run.py <path-to-repo>")
        sys.exit(1)

    source = sys.argv[1]
    repo_path = None
    try:
        try:
            repo_path = resolve_repo_source(source)
        except RepoFetchError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)

        if not os.path.isdir(repo_path):
            print(f"Error: '{source}' isn't a folder and isn't a GitHub link", file=sys.stderr)
            sys.exit(1)

        files = walk_repo(repo_path)
        print(f"Found {len(files)} file(s) in {repo_path}")

        all_chunks = []
        for f in files:
            try:
                chunks = chunk_file(f["file_path"])
                all_chunks.extend(chunks)
            except Exception as e:
                print(f"Skipping {f['relative_path']}: {e}", file=sys.stderr)

        print(f"Extracted {len(all_chunks)} code chunks")
        if not all_chunks:
            print("Error: no indexable chunks found; database left untouched.", file=sys.stderr)
            sys.exit(1)

        embedded_chunks, failed_chunks = embed_chunks(all_chunks)
        print(f"Embedded {len(embedded_chunks)} chunks successfully")
        if not embedded_chunks:
            print("Error: failed to embed any chunks; database left untouched.", file=sys.stderr)
            sys.exit(1)

        conn = get_connection()
        try:
            init_db(conn)
            replace_chunks(conn, embedded_chunks)
        finally:
            conn.close()
        print(f"Saved {len(embedded_chunks)} chunks to codebase.db")
    finally:
        cleanup_temp_dir(repo_path)


if __name__ == "__main__":
    main()