"""Exercise the five-service rollout with local Git remotes and provider doubles."""

from unittest.mock import AsyncMock

import pytest

from harn.git_providers import provider_for
from harn.git_urls import Repository
from harn.preparation import prepare_one
from harn.publication import Batch, Project, publish_project
from tests.fixtures import event
from tests.fixtures import handle_draft_update as handle_update
from tests.test_preparation import commit, git
from tests.test_publication import Remotes

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("transition", [False, True])
async def test_master_catalog(settings, store, tmp_path, monkeypatch, transition):
    settings.workspace_root = tmp_path / "workspaces"
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    targets, entries = {}, {}
    for name in ("harn", "ws2", "personal_site", "davo-tools", "reverse-proxy"):
        root = tmp_path / name
        root.mkdir()
        git(root, "init", "-q", "-b", "default")
        commit(root, "initial")
        owner = "github.com/inessa13" if name in ("davo-tools", "harn") else "bitbucket.org/davo"
        url = f"https://{owner}/{name}"
        repo = Repository.parse(url)
        git(root, "config", "--global", f"url.{root.as_uri()}.insteadOf", repo.remote)
        git(root, "checkout", "-qb", "master")
        sha = commit(root, name)
        branch = "master"
        if transition and name == "harn":
            branch = "develop"
            git(root, "checkout", "-qb", branch)
            sha = commit(root, "development")
        if transition and name == "ws2":
            git(root, "checkout", "default")
            git(root, "branch", "-D", "master")
        targets[name] = (branch, sha)
        entries[name] = dict(url=url, target_branch=branch, verification_command="true", verification_image="test")
    monkeypatch.setattr("harn.telegram.load_catalog", lambda _: entries)
    monkeypatch.setattr("harn.preparation.load_catalog", lambda _: entries)
    await handle_update(event(1, "repos: " + ", ".join(entries) + "\nCheck branch policy"), settings, store)
    assert await prepare_one(settings, store)
    if transition:
        task = await store.task(-42, 10)
        assert task.state == "FAILED" and task.failure.project == "ws2"
        assert set(await store.project_bases(1)) == {"harn"}
        entries["harn"]["target_branch"] = "master"
        commit(tmp_path / "harn", "later")
        git(tmp_path / "ws2", "checkout", "-qb", "master")
        targets["ws2"] = ("master", commit(tmp_path / "ws2", "restored"))
        await handle_update(event(2, "/retry"), settings, store)
        assert await prepare_one(settings, store)
    bases = await store.project_bases(1)
    assert {alias: (b.branch, b.sha) for alias, b in bases.items()} == targets
    remote = Remotes()
    batch = Batch(1, "claim", 1, "https://github.com/team/meta/commit/" + "a"*40, ())
    for alias, base in bases.items():
        path = settings.workspace_root / "1" / "repos" / alias
        assert git(path, "rev-parse", "ai/task-1") == base.sha
        repo = Repository.parse(base.url)
        p = Project(alias, repo, base.branch, base.sha, commit(path, "change"))
        adapter = remote.adapters[repo] = provider_for(repo)
        adapter.find_pull_request = AsyncMock(side_effect=remote.lookup(repo))
        adapter.create_pull_request = AsyncMock(side_effect=remote.create(repo))
        await publish_project(AsyncMock(), remote, adapter, batch, p)
        assert remote.prs[repo].target == targets[alias][0]
        assert remote.prs[repo].source == "ai/task-1"
