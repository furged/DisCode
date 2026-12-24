import json
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile

MAX_ZIP_BYTES = 150 * 1024 * 1024
MAX_UNZIPPED_BYTES = 600 * 1024 * 1024
DOWNLOAD_CHUNK_SIZE = 64 * 1024

GITHUB_URL_RE = re.compile(
    r"^(?:"
    r"(?:https?://)?(?:www\.)?github\.com/"
    r"|git@github\.com:"
    r"|ssh://(?:git@)?github\.com/"
    r")"
    r"(?P<owner>[^/]+)/"
    r"(?P<repo>[^/?#]+?)"
    r"(?:\.git)?"
    r"(?:/tree/(?P<tree_ref>[^?#]+)|/commit/(?P<commit_sha>[0-9a-fA-F]+))?"
    r"/?(?:[?#].*)?$"
)


class RepoFetchError(Exception):
    """Raised when a GitHub URL can't be resolved to actual repo contents."""


def parse_github_url(source):
    """Returns (owner, repo, ref_candidates, commit_sha) or None."""
    cleaned = source.strip()
    match = GITHUB_URL_RE.match(cleaned)
    if not match:
        return None
    owner = match.group("owner")
    repo = match.group("repo")
    if repo.endswith(".git"):
        repo = repo[:-4]
    commit_sha = match.group("commit_sha")
    tree_ref = match.group("tree_ref")
    ref_candidates = []
    if tree_ref:
        parts = [p for p in tree_ref.strip("/").split("/") if p]
        ref_candidates = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    return owner, repo, ref_candidates, commit_sha


def is_github_url(source):
    return parse_github_url(source) is not None


def cleanup_temp_dir(path):
    """Deletes a discode_* folder directly under the system temp dir."""
    if not path:
        return
    temp_root = os.path.realpath(tempfile.gettempdir())
    real_path = os.path.realpath(path)
    candidates = [real_path, os.path.dirname(real_path)]
    for candidate in candidates:
        parent = os.path.dirname(candidate)
        name = os.path.basename(candidate)
        if parent == temp_root and name.startswith("discode_") and os.path.isdir(candidate):
            shutil.rmtree(candidate, ignore_errors=True)
            return


def _get_default_branch(owner, repo):
    api_url = f"https://api.github.com/repos/{owner}/{repo}"
    req = urllib.request.Request(api_url, headers={"User-Agent": "DisCode"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise RepoFetchError(f"Repo not found (is it public? private repos aren't supported): {owner}/{repo}")
        raise RepoFetchError(f"GitHub API error looking up {owner}/{repo}: {e}")
    except urllib.error.URLError as e:
        raise RepoFetchError(f"Couldn't reach GitHub API: {e}")
    return data["default_branch"]


def _download_zip_url(zip_url, tmp_dir):
    zip_path = os.path.join(tmp_dir, "repo.zip")
    req = urllib.request.Request(zip_url, headers={"User-Agent": "DisCode"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp, open(zip_path, "wb") as f:
            total = 0
            while True:
                chunk = resp.read(DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_ZIP_BYTES:
                    raise RepoFetchError("Repository archive exceeds 150MB download limit")
                f.write(chunk)
        return zip_path
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise RepoFetchError(f"Failed to download {zip_url}: {e}")
    except urllib.error.URLError as e:
        raise RepoFetchError(f"Couldn't reach GitHub: {e}")


def _download_zip(owner, repo, ref, tmp_dir, try_heads_first=True):
    """Tries refs/heads/{ref} then bare {ref} on codeload.github.com."""
    urls = []
    if try_heads_first:
        urls.append(f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{ref}")
    urls.append(f"https://codeload.github.com/{owner}/{repo}/zip/{ref}")

    for url in urls:
        zip_path = _download_zip_url(url, tmp_dir)
        if zip_path is not None:
            return zip_path
    return None


def resolve_repo_source_with_meta(source):
    """
    Resolves a local path or GitHub URL, returning (path, ref_or_none).
    Downloads GitHub repos to a temp dir under tempfile.gettempdir().
    """
    source = source.strip()
    parsed = parse_github_url(source)
    if not parsed:
        return source, None

    owner, repo, ref_candidates, commit_sha = parsed
    tmp_dir = tempfile.mkdtemp(prefix=f"discode_{owner}_{repo}_")
    used_ref = None

    try:
        zip_path = None
        if commit_sha:
            zip_path = _download_zip(owner, repo, commit_sha, tmp_dir, try_heads_first=False)
            if zip_path is None:
                raise RepoFetchError(f"Couldn't find commit '{commit_sha}' on {owner}/{repo}")
            used_ref = commit_sha
        elif ref_candidates:
            for candidate in ref_candidates:
                zip_path = _download_zip(owner, repo, candidate, tmp_dir, try_heads_first=True)
                if zip_path is not None:
                    used_ref = candidate
                    break
            if zip_path is None:
                raise RepoFetchError(
                    f"Couldn't find ref '{ref_candidates[-1]}' on {owner}/{repo} (or the repo doesn't exist)"
                )
        else:
            for guess in ("main", "master"):
                zip_path = _download_zip(owner, repo, guess, tmp_dir, try_heads_first=True)
                if zip_path is not None:
                    used_ref = guess
                    break
            if zip_path is None:
                default_branch = _get_default_branch(owner, repo)
                zip_path = _download_zip(owner, repo, default_branch, tmp_dir, try_heads_first=True)
                if zip_path is None:
                    raise RepoFetchError(f"Couldn't download {owner}/{repo} (branch: {default_branch})")
                used_ref = default_branch

        try:
            with zipfile.ZipFile(zip_path) as zf:
                total_unzipped = sum(info.file_size for info in zf.infolist())
                if total_unzipped > MAX_UNZIPPED_BYTES:
                    raise RepoFetchError("Repository exceeds 600MB uncompressed size limit")
                zf.extractall(tmp_dir)
        except zipfile.BadZipFile:
            raise RepoFetchError(f"Downloaded file from {owner}/{repo} wasn't a valid zip")

        expected_path = os.path.join(tmp_dir, f"{repo}-{used_ref}")
        if os.path.isdir(expected_path):
            return expected_path, used_ref

        subdirs = [d for d in os.listdir(tmp_dir) if os.path.isdir(os.path.join(tmp_dir, d))]
        if len(subdirs) == 1:
            return os.path.join(tmp_dir, subdirs[0]), used_ref

        raise RepoFetchError(f"Downloaded {owner}/{repo} but couldn't locate its extracted contents")
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def resolve_repo_source(source):
    path, _ = resolve_repo_source_with_meta(source)
    return path
