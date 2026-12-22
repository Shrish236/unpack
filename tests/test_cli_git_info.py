from __future__ import annotations

import subprocess

import pytest

from cli.git_info import GitError, get_repo_ref, get_repo_root, parse_remote_url


@pytest.mark.parametrize(("url", "want"), [
    ("git@github.com:encode/httpx.git", ("encode", "httpx")), ("https://github.com/acme/shop.git", ("acme", "shop")),
    ("ssh://git@github.com/my-org/my-repo", ("my-org", "my-repo")), ("/tmp/remotes/acme/demo.git", ("acme", "demo")),
])
def test_remote_addresses(url: str, want: tuple[str, str]) -> None:
    assert parse_remote_url(url) == want


def test_repo_of_a_folder(tmp_path) -> None:
    with pytest.raises(GitError):
        get_repo_root(tmp_path)
    for args in (["init", "-q", "-b", "trunk"], ["remote", "add", "origin", "https://github.com/acme/shop.git"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    (tmp_path / "sub").mkdir()
    root = get_repo_root(tmp_path / "sub")
    ref = get_repo_ref(root)
    assert root.samefile(tmp_path) and (ref["owner"], ref["name"]) == ("acme", "shop")
