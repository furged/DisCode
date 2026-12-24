import os
from chunker import EXTENSION_TO_LANGUAGE

SKIP_DIRS = {
    "node_modules", ".git", "dist", "build", ".next", "coverage",
    "target", "__pycache__", ".venv", "venv", "vendor", "bin", "obj",
}

DOC_EXTENSIONS = {".md", ".mdx", ".markdown"}
SUPPORTED_EXTENSIONS = {ext.lower() for ext in EXTENSION_TO_LANGUAGE.keys()} | DOC_EXTENSIONS

MAX_FILE_SIZE_BYTES = 2 * 1024 * 1024  # 2MB
SAMPLE_BYTES = 16 * 1024
MAX_AVG_LINE_LENGTH = 200
HEADER_CHECK_CHARS = 600

GENERATED_NAME_MARKERS = (".min.", ".bundle.", ".pb.go", "_pb2.py", ".generated.")
GENERATED_HEADER_MARKERS = ("@generated", "code generated", "do not edit", "auto-generated")


def _check_generated_name(file_name):
    lower = file_name.lower()
    for marker in GENERATED_NAME_MARKERS:
        if marker in lower:
            return f"generated filename ({marker})"
    return None


def _check_code_content(full_path):
    try:
        with open(full_path, "rb") as f:
            raw = f.read(SAMPLE_BYTES)
    except OSError as e:
        return f"unreadable ({e})"

    sample = raw.decode("utf-8", errors="replace")
    header = sample[:HEADER_CHECK_CHARS].lower()
    for marker in GENERATED_HEADER_MARKERS:
        if marker in header:
            return f"generated header ({marker})"

    lines = sample.splitlines()
    if lines:
        avg_len = sum(len(line) for line in lines) / len(lines)
        if avg_len > MAX_AVG_LINE_LENGTH:
            return f"avg line length {int(avg_len)} > {MAX_AVG_LINE_LENGTH}"

    return None


def walk_repo_report(root_dir):
    """
    Walks root_dir recursively, returning (files, skipped).
    files: list of {"file_path": ..., "relative_path": ...}
    skipped: list of {"relative_path": ..., "reason": ...}
    """
    files = []
    skipped = []

    for current_dir, dir_names, file_names in os.walk(root_dir):
        dir_names[:] = [d for d in dir_names if d not in SKIP_DIRS]

        for file_name in file_names:
            ext = os.path.splitext(file_name)[1].lower()
            if ext not in SUPPORTED_EXTENSIONS:
                continue

            full_path = os.path.join(current_dir, file_name)
            relative_path = os.path.relpath(full_path, root_dir)

            try:
                size = os.path.getsize(full_path)
            except OSError as e:
                skipped.append({"relative_path": relative_path, "reason": f"stat failed ({e})"})
                continue

            if size > MAX_FILE_SIZE_BYTES:
                skipped.append({"relative_path": relative_path, "reason": "exceeds 2MB limit"})
                continue

            name_reason = _check_generated_name(file_name)
            if name_reason:
                skipped.append({"relative_path": relative_path, "reason": name_reason})
                continue

            is_doc = ext in DOC_EXTENSIONS
            if not is_doc:
                content_reason = _check_code_content(full_path)
                if content_reason:
                    skipped.append({"relative_path": relative_path, "reason": content_reason})
                    continue

            files.append({
                "file_path": full_path,
                "relative_path": relative_path,
            })

    return files, skipped


def walk_repo(root_dir):
    files, _ = walk_repo_report(root_dir)
    return files