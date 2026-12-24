import io
import os
import tempfile
import zipfile

import pytest

import repo_source


@pytest.mark.parametrize(
    "url,expected",
    [
        ("github.com/o/r", ("o", "r", [], None)),
        ("www.github.com/o/r", ("o", "r", [], None)),
        ("http://github.com/o/r/", ("o", "r", [], None)),
        ("https://www.github.com/o/r.git?tab=readme#top", ("o", "r", [], None)),
        ("git@github.com:o/r.git", ("o", "r", [], None)),
        ("ssh://git@github.com/o/r.git", ("o", "r", [], None)),
        ("github.com/o/r/tree/feat/sub/dir", ("o", "r", ["feat", "feat/sub", "feat/sub/dir"], None)),
        ("https://github.com/o/r/commit/deadbeef", ("o", "r", [], "deadbeef")),
    ],
)
def test_parse_github_url_variants(url, expected):
    assert repo_source.parse_github_url(url) == expected
    assert repo_source.is_github_url(url) is True


def test_cleanup_temp_dir_only_removes_discode_under_temp(tmp_path):
    user_dir = tmp_path / "discode_user_folder"
    user_dir.mkdir()
    repo_source.cleanup_temp_dir(str(user_dir))
    assert user_dir.exists()

    real_tmp = tempfile.mkdtemp(prefix="discode_test_")
    nested = os.path.join(real_tmp, "repo-main")
    os.makedirs(nested)
    repo_source.cleanup_temp_dir(nested)
    assert not os.path.exists(real_tmp)


def test_resolve_repo_source_tries_shortest_ref_and_cleans_up_on_error(monkeypatch):
    tried_urls = []

    def fake_download(url, tmp_dir):
        tried_urls.append(url)
        return None

    monkeypatch.setattr(repo_source, "_download_zip_url", fake_download)
    with pytest.raises(repo_source.RepoFetchError):
        repo_source.resolve_repo_source("github.com/o/r/tree/feat/sub")

    assert tried_urls == [
        "https://codeload.github.com/o/r/zip/refs/heads/feat",
        "https://codeload.github.com/o/r/zip/feat",
        "https://codeload.github.com/o/r/zip/refs/heads/feat/sub",
        "https://codeload.github.com/o/r/zip/feat/sub",
    ]


@pytest.mark.skipif(os.getenv("RUN_NETWORK_TESTS") != "1", reason="opt-in network test")
def test_network_download_public_repo():
    path, ref = repo_source.resolve_repo_source_with_meta("github.com/octocat/Hello-World")
    try:
        assert os.path.isdir(path)
        assert ref in ("main", "master")
    finally:
        repo_source.cleanup_temp_dir(path)
