import json
import subprocess
from types import SimpleNamespace

import pytest

from harn import rebase_git as replay
from harn.interfaces import Blocked


def git(root, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args], cwd=root, text=True
    ).strip()


def repository(tmp_path, conflict=True, task_id=11):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-b", "master", str(remote))
    source = tmp_path / "source"
    git(tmp_path, "init", "-b", "master", str(source))

    def commit(name, text):
        (source / name).write_text(text + "\n")
        git(source, "add", name)
        git(source, "commit", "-m", name)
        return git(source, "rev-parse", "HEAD")

    commit("report", "original")
    git(source, "switch", "-c", f"ai/task-{task_id}")
    commit("extra", "second file")
    head = commit("report", "approved")
    git(source, "switch", "master")
    master = commit("report" if conflict else "upstream", "new master")
    git(source, "push", str(remote), "--all")
    row = SimpleNamespace(head=head, master=master, task_id=task_id, token="1" * 32)
    repo = SimpleNamespace(remote=str(remote), number=8)
    return row, repo


def test_task_11(tmp_path):
    row, repo = repository(tmp_path)
    candidate, context = replay.replay(tmp_path, row, repo, [])
    assert not candidate and list(context["paths"]) == ["report"]
    row.context = json.dumps(context)
    replay.prepare_context(tmp_path, row.token, context, {"proposal.md": b"Approved"})
    parent = replay.directory(tmp_path, row.token)
    assert (parent / "inputs/task/report").read_text() == "approved\n"
    assert (parent / "inputs/upstream/report").read_text() == "new master\n"
    assert (parent / "inputs/base/report").read_text() == "original\n"
    for files in ({"other": "bad"}, {"report": "<<<<<<< bad\n"}, {"report": None}):
        with pytest.raises(Blocked):
            replay.apply_files(parent / "checkout", context, files)
    row.result = json.dumps({"files": {"report": "approved + new master\n"}})
    sha, context = replay.replay(tmp_path, row, repo, [row])
    assert sha and not context
    assert (parent / "checkout/report").read_text() == "approved + new master\n"
    assert git(repo.remote, "rev-parse", "ai/task-11") == row.head
    assert git(tmp_path / "source", "rev-parse", "HEAD") == row.master
    assert repo.number == 8


def test_clean_restart_and_noop(tmp_path):
    row, repo = repository(tmp_path, False)
    for _ in range(2):
        candidate, context = replay.replay(tmp_path, row, repo, [])
        assert not context
    path = replay.directory(tmp_path, row.token) / "checkout"
    assert git(path, "rev-list", "--count", row.master + "..HEAD") == "2"
    git(
        path,
        "push",
        "--force-with-lease=refs/heads/ai/task-11:" + row.head,
        repo.remote,
        "HEAD:refs/heads/ai/task-11",
    )
    with pytest.raises(Blocked):
        replay.replay(tmp_path, row, repo, [])
    row.head = candidate
    assert replay.replay(tmp_path, row, repo, []) == (candidate, None)
    other = replay.directory(tmp_path, "2" * 32)
    other.mkdir()
    replay.cleanup(tmp_path, row.token)
    assert other.exists() and not path.exists()


def test_unrelated_and_empty(tmp_path):
    row, repo = repository(tmp_path)
    source = tmp_path / "source"
    git(source, "switch", "--orphan", "other")
    git(source, "commit", "--allow-empty", "-m", "unrelated")
    git(source, "push", repo.remote, "HEAD:refs/heads/ai/task-12")
    row.head = git(source, "rev-parse", "HEAD")
    row.task_id = 12
    with pytest.raises(Blocked):
        replay.replay(tmp_path, row, repo, [])
    row.head = git(source, "rev-parse", "master^")
    git(source, "push", repo.remote, "master^:refs/heads/ai/task-13")
    row.task_id = 13
    with pytest.raises(Blocked):
        replay.replay(tmp_path, row, repo, [])


def test_lease_rejection(tmp_path):
    from harn.git_transport import PushRejected, push_verified

    row, repo = repository(tmp_path, False)
    row.candidate, _ = replay.replay(tmp_path, row, repo, [])
    bare = tmp_path / "trusted.git"
    replay.export(tmp_path, row, bare)
    ref = "refs/heads/ai/task-11"
    for target in ("refs/heads/master", "refs/heads/ai/task-12", ref + ":other"):
        with pytest.raises(PushRejected):
            push_verified(bare, repo, row.candidate + ":" + target, None, lease=(11, row.head))
    for tip in (row.master, None):
        if tip:
            git(repo.remote, "update-ref", ref, tip)
        else:
            git(repo.remote, "update-ref", "-d", ref)
        with pytest.raises(PushRejected):
            push_verified(bare, repo, row.candidate + ":" + ref, None, lease=(11, row.head))
        assert git(repo.remote, "branch", "--list", "ai/task-11").strip() == ("ai/task-11" if tip else "")
    assert git(repo.remote, "rev-parse", "master") == row.master
