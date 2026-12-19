import subprocess

import pytest

from harn.verification_checkout import prepare
from tests.test_recording import commit, git


@pytest.mark.parametrize("revision", ["base", "local", "missing"])
def test_clean_checkout(tmp_path, revision):
    repo = tmp_path / "source"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    commit(repo, ".gitignore", b"dependencies\n")
    base = git(repo, "rev-parse", "HEAD").decode().strip()
    git(repo, "checkout", "-b", "ai/task-3")
    commit(repo, "report", b"local")
    local = git(repo, "rev-parse", "HEAD").decode().strip()
    (repo / "dependencies").touch()
    git(repo, "config", "test.secret", "private")
    git(repo, "gc")
    target = tmp_path / "target"
    target.mkdir()
    if revision == "missing":
        with pytest.raises(subprocess.CalledProcessError):
            prepare(repo, target, "f" * 40)
        return
    sha = base if revision == "base" else local
    prepare(repo, target, sha)
    assert git(target, "rev-parse", "HEAD").decode().strip() == sha
    assert git(target, "rev-parse", "--abbrev-ref", "HEAD").strip() == b"HEAD"
    assert not (target / "dependencies").exists()
    assert not (target / ".git/objects/info/alternates").exists()
    assert b"private" not in git(target, "config", "--local", "--list")
    assert (target / "report").exists() == (revision == "local")
    (target / "report").write_text("modified")
    assert (repo / "report").read_bytes() == b"local"
