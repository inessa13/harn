"""A real Git remote and restartable journal with a simulated Bitbucket API."""

import json
import sqlite3
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from harn import finalization, finalization_runs, rebases, release_runs, release_versioning, task_releases
from harn.deployments import Run
from harn.interfaces import Blocked, Inspection, PullRequest, PullState
from harn.telegram import deliver_one
from tests.fixtures import event
from tests.test_rebase_git import git
from tests.test_rebases import begin, setup, verify
from tests.test_recording import TOPIC
from tests.test_release_runs import actor
from tests.test_release_versioning import site_metadata

pytestmark = pytest.mark.asyncio


class Site:
    def __init__(self, host, source):
        self.p = host.p
        self.repository = host.repo
        self.remote = host.remote
        self.source = source
        self.pr = host.pr
        self.pull = None
        self.staging = self.master
        self.merged = {}
        self.posts = 0
        self.deployed = []
        self.release_version_passed = AsyncMock(return_value=False)
        self.evidence = AsyncMock(return_value=("RELEASED", "deployment-1"))
        self.resolve_branch = host.resolve_branch
        self.ancestor = host.ancestor

    @property
    def master(self):
        return git(self.remote, "rev-parse", "master")

    @property
    def destination(self):
        return self.master

    async def preflight(self, sha):
        return dict(sha=self.staging, config="site", branch="master", latest="initial", current="initial")

    async def dispatch(self, sha, branch):
        assert branch == "master"
        self.deployed.append(sha)
        return Run("pipeline", "https://bitbucket.org/example/ui/pipelines/results/42")

    async def find_pull_request(self, source, target, *, open_only=False):
        for pr in (self.pr, self.pull):
            if pr and pr.source == source and (not open_only or pr.number not in self.merged):
                return (await self.inspect_pull(pr.number)).pr

    async def create_pull_request(self, source, target, title, approval):
        assert source == "ai/release-task-11" and target == "master"
        assert title == getattr(self, "title", "Release personal_site 1.2.1") and approval == self.p.approval
        self.posts += 1
        self.pull = PullRequest(self.repository, source, target, 9, self.pr.url[:-1] + "9", PullState.OPEN,
                                self.resolve_branch(source).sha, f"Approved specification: {approval}")
        raise TimeoutError("POST response lost")

    async def inspect_pull(self, number):
        pr = self.pr if number == self.pr.number else self.pull
        if number in self.merged:
            head, merge = self.merged[number]
            return Inspection(replace(pr, sha=head, state=PullState.MERGED), self.master, merge, False,
                              (await self.parents(merge))[0])
        return Inspection(replace(pr, sha=self.resolve_branch(pr.source).sha), self.master, None, True, self.master)

    async def parents(self, sha):
        return git(self.remote, "show", "-s", "--format=%P", sha).split()

    async def merge(self, live):
        assert live.pr.number not in self.merged
        git(self.source, "fetch", self.remote, live.pr.source)
        git(self.source, "merge", "--no-ff", "-m", "Merge PR", "FETCH_HEAD")
        git(self.source, "push", self.remote, "master")
        self.merged[live.pr.number] = live.pr.sha, self.master
        return self.master


async def prepare_site(store, settings, tmp_path, monkeypatch, mode):
    host = await setup(store, settings, tmp_path, monkeypatch, alias="ui", changed=("ui",), conflict=False)
    policy = release_versioning.SITE_POLICY
    monkeypatch.setitem(release_versioning.POLICIES, host.repo, {policy: release_versioning.PersonalSitePolicy()})
    entry = {"url": host.p.repository, "release_versioning": policy}
    monkeypatch.setattr(task_releases, "load_catalog", lambda *args, **kwargs: {"ui": entry})
    source = tmp_path / "source"
    site_metadata(source)
    git(source, "add", ".")
    git(source, "commit", "-m", "Site baseline")
    git(source, "push", host.remote, "master")
    if mode == "versioned":
        git(source, "switch", host.pr.source)
        git(source, "rebase", "master")
        site_metadata(source, "1.2.1")
        git(source, "commit", "-am", "Prepared version")
        git(source, "push", "--force", host.remote, host.pr.source)
        git(source, "switch", "master")
    head = host.resolve_branch(host.pr.source).sha
    with sqlite3.connect(settings.database_path) as db:
        for table in ("verification_projects", "verification_runs", "implementation_heads"):
            db.execute(f"UPDATE {table} SET sha=? WHERE alias='ui'", (head,))
        db.execute("UPDATE publications SET sha=?,remote_tip=? WHERE alias='ui'", (head, head))
        db.execute("UPDATE draft_runs SET result=? WHERE run_id=?",
                   (json.dumps({"changes": "fix: Correct report"}), host.p.implementation))
    site = Site(host, source)
    monkeypatch.setattr(task_releases, "provider_for", lambda *args: site)
    monkeypatch.setattr(task_releases, "Deployments", lambda *args: site)
    monkeypatch.setattr(finalization, "provider_for", lambda *args: site)
    if mode != "open":
        await site.merge(await site.inspect_pull(8))
    return site


async def project(store):
    async with store.engine.connect() as conn:
        item, = await release_runs.published(conn, 11)
        assert not item.broken
        return item


@pytest.mark.parametrize("mode", ["open", "supplement", "versioned"])
@pytest.mark.parametrize("automatic", [False, True])
async def test_site_release(store, settings, tmp_path, monkeypatch, bot, open_store, mode, automatic):
    site = await prepare_site(store, settings, tmp_path, monkeypatch, mode)
    base = site.master
    if automatic:
        await store.toggle_auto(replace(actor, update_id=8000), settings)
        await task_releases.check_automation(settings, store)
        bot.send_message.return_value = event(801, thread_id=TOPIC).message
        while await deliver_one(bot, store):
            pass
    elif mode == "supplement":
        await task_releases.callback(settings, store, replace(actor, update_id=8000), "s", str(site.p.selection))
    else:
        await begin(store, settings, site, "s")
    if mode != "versioned":
        await rebases.poll(settings, store)
        assert (await project(store)).rebase.phase == "VERIFYING"
        check = await verify(store)
        await rebases.poll(settings, store)
        assert (await project(store)).rebase.phase == "PUSHING"
        await rebases.poll(settings, store)
        if mode == "supplement":
            assert site.posts == 1
            assert git(site.remote, "rev-parse", check.sha + "^") == base
            assert git(site.remote, "diff", "--name-only", base, check.sha).splitlines() == [
                "pyproject.toml", "uv.lock", "web/__init__.py"]
            await store.engine.dispose()
            store = await open_store()
            await rebases.poll(settings, store)
        await rebases.poll(settings, store)
        assert (await project(store)).rebase.phase == "UPDATED"
        assert site.release_version_passed.await_count == 1
        assert site.master == base
        site.release_version_passed.return_value = True
        await rebases.poll(settings, store)
        if mode == "supplement" and not automatic:
            assert not (await project(store)).attempt_id
            async with store.engine.connect() as conn:
                token, = (await conn.exec_driver_sql("SELECT token FROM release_previews WHERE consumed=0")).one()
                text, = (await conn.exec_driver_sql("SELECT reply FROM release_events WHERE markup IS NOT NULL")).one()
            assert "Original PR: #8" in text and "Release PR: #9 · CI passed" in text
            assert "requested" in await task_releases.callback(settings, store, actor, "c", token)
    await task_releases.check_releases(settings, store)
    assert (await project(store)).state == "MERGED"
    merge = site.master
    assert not site.deployed
    assert site.posts == int(mode == "supplement")
    assert len(site.merged) == 1 + site.posts
    await store.engine.dispose()
    store = await open_store()
    await task_releases.check_releases(settings, store)
    assert not site.deployed
    git(site.remote, "tag", "v1.2.1", merge)
    await task_releases.check_releases(settings, store)
    assert site.deployed == [merge]
    await task_releases.check_releases(settings, store)
    assert (await project(store)).state == "RELEASED"
    async with store.engine.connect() as conn:
        branches = (await conn.exec_driver_sql("SELECT binding FROM finalization_steps WHERE kind='branch'")).all()
        _, text, markup = await finalization_runs.announcement(conn, 11)
    assert len(branches) == 1 + site.posts and "v1.2.1" in text
    assert "/src/v1.2.1" in markup and "/pipelines/results/42" in markup
    if site.posts:
        assert "Release PR" in markup and "Original PR" in markup
    for binding, in branches:
        branch = SimpleNamespace(**json.loads(binding))
        assert "removed" in await finalization.clean_branch(settings, 11, branch)
    assert git(site.remote, "branch", "--list", "ai/*") == ""


@pytest.mark.parametrize("change", ["master", "branch"])
async def test_stale_site_release(store, settings, tmp_path, monkeypatch, change):
    site = await prepare_site(store, settings, tmp_path, monkeypatch, "supplement")
    await task_releases.callback(settings, store, actor, "s", str(site.p.selection))
    await rebases.poll(settings, store)
    await verify(store)
    for _ in range(3):
        await rebases.poll(settings, store)
    ready = await project(store)
    assert ready.original_pr["number"] == 8
    git(site.source, "commit", "--allow-empty", "-m", "Unexpected change")
    branch = "master" if change == "master" else ready.source
    git(site.source, "push", "--force", site.remote, f"HEAD:{branch}")
    site.release_version_passed.return_value = True
    await rebases.poll(settings, store)
    assert (await project(store)).rebase.phase == "FAILED"
    assert not site.deployed and site.posts == 1 and len(site.merged) == 1
    with pytest.raises(Blocked):
        await task_releases.proposal(settings, await project(store))


async def test_site_timeout_and_deployment_retry_keep_both_prs(store, settings, tmp_path, monkeypatch, open_store):
    site = await prepare_site(store, settings, tmp_path, monkeypatch, "supplement")
    await task_releases.callback(settings, store, actor, "s", str(site.p.selection))
    await rebases.poll(settings, store)
    await verify(store)
    site.release_version_passed.return_value = True
    for _ in range(4):
        await rebases.poll(settings, store)
    async with store.engine.connect() as conn:
        token, = (await conn.exec_driver_sql("SELECT token FROM release_previews WHERE consumed=0")).one()
    assert "cancelled" in await task_releases.callback(settings, store, actor, "x", token)
    await begin(store, settings, site, "s", update=8001)
    await task_releases.check_releases(settings, store)
    merge = site.master
    with sqlite3.connect(settings.database_path) as db:
        db.execute("UPDATE release_attempts SET updated_at=datetime('now','-6 minutes')")
    await task_releases.check_releases(settings, store)
    failed = await project(store)
    assert failed.state == "FAILED" and "v1.2.1" in failed.reason and not site.deployed
    git(site.remote, "tag", "v1.2.1", merge)
    git(site.source, "commit", "--allow-empty", "-m", "Later change")
    git(site.source, "push", site.remote, "master")
    site.evidence.side_effect = [("FAILED", "deployment-1"), ("RELEASED", "deployment-2")]
    for update, expected in [(8002, "FAILED"), (8003, "RELEASED")]:
        await store.engine.dispose()
        store = await open_store()
        await begin(store, settings, site, "s", update=update)
        await task_releases.check_releases(settings, store)
        await task_releases.check_releases(settings, store)
        assert (await project(store)).state == expected
    assert site.deployed == [merge, merge] and site.posts == 1 and len(site.merged) == 2


async def test_site_unknown_creation_only_reads(store, settings, tmp_path, monkeypatch):
    site = await prepare_site(store, settings, tmp_path, monkeypatch, "supplement")
    site.create_pull_request = AsyncMock(side_effect=TimeoutError)
    await task_releases.callback(settings, store, actor, "s", str(site.p.selection))
    await rebases.poll(settings, store)
    await verify(store)
    for _ in range(5):
        await rebases.poll(settings, store)
    assert site.create_pull_request.await_count == 1
    pending = await project(store)
    assert pending.busy and pending.rebase.phase == "PR_UNKNOWN"
    assert len(site.merged) == 1 and not site.deployed
