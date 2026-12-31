import os
import sqlite3
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import pytest

from harn import git_transport
from harn.git_urls import Repository
from harn.inspect_checkouts import inspect_checkout
from harn.publication_git import PublicationGit
from harn.verification_checkout import prepare
from tests.fixtures import GIT_URLS
from tests.https_git import bitbucket_endpoint
from tests.test_publication import Remotes, verified
from tests.test_recording import TOPIC, commit, git, remote


pytestmark = pytest.mark.asyncio


class LocalInspection(PublicationGit):
    def offline(self, path, batch, p, output=None):
        if output is None:
            return inspect_checkout(path, batch.source, p.base)
        with TemporaryDirectory() as empty:
            prepare(path, Path(empty), p.sha, export=output)


@pytest.mark.parametrize("problem", [
    "origin", "other_slug", "pushurl", "rewrite", "branch", "dirty", "hidden", "untracked", "diverged", "moved", "missing", "extra",
])
async def test_preflight_unchanged_last_repo(problem, settings, store, tmp_path):
    root = await verified(settings, store, tmp_path, ("api",))
    repo = root / "repos/ui"
    if problem == "origin":
        git(repo, "remote", "set-url", "origin", "https://github.com/team/wrong")
    elif problem == "other_slug":
        git(repo, "remote", "set-url", "origin", "https://bitbucket.org/example/other")
    elif problem == "hidden":
        git(repo, "update-index", "--assume-unchanged", "report")
        (repo / "report").write_text("dirty")
    elif problem == "pushurl":
        git(repo, "remote", "set-url", "--push", "origin", "https://github.com/team/wrong")
    elif problem == "rewrite":
        git(repo, "config", "url.https://example.invalid/.pushInsteadOf", "git@ssh.bitbucket.org:")
    elif problem == "branch":
        git(repo, "branch", "-m", "wrong")
    elif problem == "dirty":
        (repo / "report").write_text("dirty")
    elif problem == "untracked":
        (repo / "untracked").touch()
    elif problem == "diverged":
        git(repo, "checkout", "--orphan", "new")
        commit(repo, "report", b"unrelated")
        git(repo, "branch", "-M", "ai/task-3")
    elif problem == "moved":
        commit(repo, "report", b"new")
    elif problem == "missing":
        repo.rename(root / "old")
    else:
        (root / "repos/extra").mkdir()
    publisher = LocalInspection(settings)
    publisher.tip = Mock(side_effect=AssertionError("premature network read"))
    publisher.push = Mock(side_effect=AssertionError("premature write"))
    remote = Remotes()
    await remote.run(store, publisher)
    task = await store.task(-42, TOPIC)
    assert task.state == "FAILED" and "preflight" in task.failure.reason
    assert task.failure.project == (None if problem == "extra" else "ui")
    assert not remote.lookups and not remote.posts


def local_remotes(tmp_path, monkeypatch):
    repos = {}
    for i, (alias, url) in enumerate(GIT_URLS.items()):
        bare = tmp_path / "example" / (alias + ".git")
        bare.mkdir(parents=True)
        git(bare, "init", "--bare")
        monkeypatch.setenv(f"GIT_CONFIG_KEY_{i}", f"url.{bare.as_uri()}.insteadOf")
        monkeypatch.setenv(f"GIT_CONFIG_VALUE_{i}", Repository.parse(url).remote)
        repos[alias] = bare
    monkeypatch.setenv("GIT_CONFIG_COUNT", str(len(GIT_URLS)))
    return repos


@pytest.mark.parametrize("real_docker", [False, pytest.param(True, marks=pytest.mark.skipif(
    os.getenv("HARN_TEST_DOCKER") != "1", reason="requires Docker and worker image"))])
async def test_push_exact_pack(real_docker, settings, store, db_path, tmp_path, monkeypatch):
    root = await verified(settings, store, tmp_path, ("api",))
    repo = root / "repos/api"
    blocked = tmp_path / "ran-hook"
    hook = repo / ".git/hooks/pre-push"
    hook.write_text(f"#!/bin/sh\ntouch {blocked}\nexit 1\n")
    hook.chmod(0o755)
    git(repo, "config", "credential.helper", f"!touch {blocked}")
    git(repo, "config", "push.followTags", "true")
    sha = git(repo, "rev-parse", "HEAD").decode().strip()
    git(repo, "checkout", "-b", "other")
    commit(repo, "unrelated", b"private")
    private = git(repo, "rev-parse", "HEAD").decode().strip()
    git(repo, "checkout", "ai/task-3")
    git(repo, "gc")
    repos = local_remotes(tmp_path, monkeypatch)
    monkeypatch.setenv("HARN_GITHUB_TOKEN", "private")
    calls = []
    original = git_transport._run_git

    def capture(*args, cwd, env=None):
        assert repo not in cwd.parents and repo != cwd
        assert "HARN_GITHUB_TOKEN" not in git_transport.git_environment()
        if "push" in args:
            assert git(cwd, "rev-parse", "--is-bare-repository").strip() == b"true"
            assert git(cwd, "remote") == b""
            with pytest.raises(subprocess.CalledProcessError):
                git(cwd, "cat-file", "-e", private)
            calls.append(args)
        return original(*args, cwd=cwd, env=env)

    monkeypatch.setattr(git_transport, "_run_git", capture)
    publisher = PublicationGit(settings) if real_docker else LocalInspection(settings)
    remote = Remotes()
    remote.tips[Repository.parse(GIT_URLS["api"])] = sha
    await remote.run(store, publisher)
    task = await store.task(-42, TOPIC)
    assert task.state == "IMPLEMENTED", task.failure
    assert not blocked.exists()
    args, = calls
    ref = "refs/heads/ai/task-3"
    assert args[args.index("--") + 1:] == (GIT_URLS["api"], f"{sha}:{ref}")
    assert not any("force" in arg or arg.startswith("+") or arg == "-f" for arg in args)
    assert git(repos["api"], "show-ref").decode().splitlines() == [f"{sha} {ref}"]
    assert git(repos["ui"], "branch") == b""
    example = Path("docs/workspace.md").read_text().split("## Publish verified branches")[1].split("```sh")[1].split("```")[0]
    for alias, bare in repos.items():
        output = subprocess.check_output(["sh", "-ec", example], cwd=tmp_path,
                                         env={**os.environ, "REMOTE": str(bare), "TASK_ID": "3"})
        assert output == (f"{sha}\t{ref}\n".encode() if alias == "api" else b"")
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT sha,remote_tip FROM publications").fetchall() == [(sha, sha)]


async def test_mixed_repair_and_publication(settings, store, tmp_path, db_path, bot, remote, open_store, monkeypatch):
    import json
    from functools import partial

    import httpx
    from pydantic import SecretStr

    from harn.git_providers import provider_for
    from harn.git_urls import Host
    from harn.publication import publish_one
    from harn.publication_runs import PublicationQueue
    from harn.telegram import deliver_one
    from harn.verification_runs import Result, VerificationQueue
    from tests.test_implementation import complete, hourly_to_daily, launch, runtime_for
    from tests.test_pull_requests import item, page
    from tests.test_verification import passed, retry, start

    root, drafts, runtime, run = await hourly_to_daily(store, settings, db_path, tmp_path, remote, bot)
    commit(root / "repos/api", "report", b"daily")
    commit(root / "repos/ui", "report", b"missing label")
    implementation_thread = await complete(drafts, runtime, run, {"changes": "Daily report", "tests": "Passed"})
    repos = local_remotes(tmp_path, monkeypatch)
    checks = VerificationQueue(store.engine)
    await passed(checks, "api")
    defect = await start(checks)
    await checks.finish(defect, Result(1, "Missing daily label"))
    await checks.cleaned(defect)
    assert all(git(repo, "branch") == b"" for repo in repos.values())
    await retry(store, settings)
    runtime = runtime_for(settings, root)
    repair = await launch(drafts, runtime)
    assert "Missing daily label" in repair.input and repair.resume_thread == implementation_thread
    assert repair.revision == 2 and repair.spec_commit == run.spec_commit
    commit(root / "repos/ui", "report", b"Daily")
    await complete(drafts, runtime, repair, {"changes": "Fixed label", "tests": "Passed"})
    verified_heads = {alias: (await passed(checks, alias)).sha for alias in repos}
    task = await store.task(-42, TOPIC)
    assert task.state == "PUBLISHING"
    settings.github_token = SecretStr("offline")
    settings.bitbucket_email = SecretStr("test@example.org")
    settings.bitbucket_api_token = SecretStr("offline")
    prs = {}
    posts = []
    blocked = True

    def respond(req):
        github = req.url.host == "api.github.com"
        alias = "api" if github else "ui"
        host = Host.GITHUB if github else Host.BITBUCKET
        if blocked and not github:
            return httpx.Response(403)
        if req.method == "GET":
            return page(host, [prs[alias]] if alias in prs else [])
        payload = json.loads(req.content)
        body = payload["body"] if github else payload["description"]
        assert body == "Approved specification: " + task.spec_url
        assert git(repos[alias], "rev-parse", "ai/task-3").decode().strip() == verified_heads[alias]
        posts.append(alias)
        path = f"example/{alias}"
        endpoint = "pull" if github else "pull-requests"
        prs[alias] = item(host, source="ai/task-3", target="main", src=path, dst=path,
                          sha=verified_heads[alias], body=body, url=f"https://{host}/{path}/{endpoint}/5")
        if github:
            raise httpx.ReadTimeout("lost create response")
        return httpx.Response(201, json=prs[alias])

    providers = partial(provider_for, settings=settings, transport=httpx.MockTransport(respond))
    publisher = LocalInspection(settings)
    with bitbucket_endpoint(tmp_path, monkeypatch, "offline"):
        await publish_one(PublicationQueue(store.engine, providers), publisher, providers)
        assert (await store.task(-42, TOPIC)).state == "FAILED" and posts == ["api"]
        store = await open_store()
        blocked = False
        await retry(store, settings, 500)
        await publish_one(PublicationQueue(store.engine, providers), publisher, providers)
    assert posts == ["api", "ui"] and (await store.task(-42, TOPIC)).state == "IMPLEMENTED"
    while await deliver_one(bot, store):
        pass
    result = next(call.kwargs["text"] for call in bot.send_message.await_args_list
                  if call.kwargs["text"].startswith("Task #3 · IMPLEMENTED"))
    assert result.count("passed (exit 0)") == 2
    assert "github.com/example/api/pull/5" in result and "bitbucket.org/example/ui/pull-requests/5" in result
    progress = bot.send_message.await_args.kwargs["text"]
    assert "Awaiting release" in progress and "Release progress: 0/2" in progress
