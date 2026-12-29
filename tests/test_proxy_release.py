"""The proxy has one version file and requires both pipeline and staging proof."""

import json
from dataclasses import asdict
from hashlib import sha256
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from harn import deployments, release_versioning as versions, task_releases
from harn.deployments import Deployments
from harn.interfaces import Blocked, ProviderError
from tests.test_rebase_git import git

PROXY = versions.PROXY
POLICY = versions.PROXY_POLICY


@pytest.mark.parametrize("evidence,expected", [("fix: Repair", "0.5.2"), ("feat: Add", "0.6.0"),
                                                ("fix: Repair\nfeat: Add", "0.6.0"), ("unknown", "0.6.0")])
def test_proxy_version(tmp_path, evidence, expected):
    git(tmp_path, "init", "-b", "master")
    (tmp_path / "VERSION").write_text("0.5.1\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "Baseline")
    base = git(tmp_path, "rev-parse", "HEAD")
    policy = versions.handler(PROXY, POLICY)
    version = policy.plan(tmp_path, base, evidence)
    assert version.version == expected and version.tag == "v" + expected
    plan = dict(policy=POLICY, **asdict(version))
    candidate = versions.prepare(tmp_path, PROXY, plan, base)
    assert candidate != base and versions.prepare(tmp_path, PROXY, plan, candidate) == candidate
    assert policy.merged(tmp_path, base, candidate) == version
    for value in ("0.5.3", "0.5.2\n\n", "0.05.1", "0.6.0b1"):
        (tmp_path / "VERSION").write_text(value)
        with pytest.raises((ValueError, Blocked)):
            policy.apply(tmp_path, version)


def test_identity_and_supplement():
    entry = dict(release_versioning=POLICY, target_branch="master")
    versions.check_proxy("reverse-proxy", PROXY, entry)
    for repo, alias, target in ((versions.WS2, "reverse-proxy", "master"), (PROXY, "proxy", "master"),
                                (PROXY, "reverse-proxy", "main")):
        with pytest.raises(Blocked):
            versions.check_proxy(alias, repo, dict(entry, target_branch=target))
    with pytest.raises(Blocked, match="separate verified"):
        task_releases.auto_plan(dict(supplement=True, versioning=dict(policy=POLICY)))


class Cloud:
    files = {"scripts/deploy.sh": b"forced",
             "bitbucket-pipelines.yml": b"pipelines: {custom: {deploy: [{step: {deployment: staging}}]}}"}
    wrong = None
    dispatched = None

    def __init__(self):
        self.entries = []

    def success(self, n):
        uid = "{" + str(UUID(int=n)) + "}"
        sha = str(n) * 40
        release = dict(commit=dict(hash=sha), pipeline=dict(uuid=uid), created_on=f"2026-01-0{n}T12:00:00Z")
        self.entries.insert(0, dict(uuid=f"d{n}", environment=dict(name="staging"), release=release,
                                    state=dict(name="COMPLETED", status=dict(name="SUCCESSFUL"))))
        return sha

    def __call__(self, req):
        def ok(**data):
            return httpx.Response(200, json=data)
        path = req.url.path.split("davo/reverse-proxy")[-1]
        if path == "":
            return ok(mainbranch=dict(name="master"))
        if path == "/deployments":
            return ok(values=self.entries)
        if path == "/refs/branches/master":
            return ok(target=dict(hash="5" * 40))
        if path.startswith("/merge-base/"):
            return ok(hash=path.split("/")[-1].split("..")[0])
        if path.startswith("/src/"):
            _, _, sha, name = path.split("/", 3)
            if (sha, name) == self.wrong:
                return httpx.Response(200, content=b"bash -s < streamed-script")
            return httpx.Response(200, content=self.files[name])
        if path == "/pipelines":
            if req.method == "POST":
                self.dispatched = json.loads(req.content)["target"]
                return httpx.Response(201, json=dict(uuid=str(UUID(int=4)), build_number=4))
            return ok(values=[])
        assert path.startswith("/pipelines/")
        uid = path.split("/")[-1]
        n = UUID(uid).int
        target = dict(commit=dict(hash=str(n) * 40), selector=dict(type="custom", pattern="deploy"),
                      ref_type="branch", type="pipeline_ref_target", ref_name="master")
        if self.wrong == "branch":
            target["ref_name"] = "other"
        return ok(uuid=uid, build_number=n, repository=dict(full_name=PROXY.path), target=target,
                  state=dict(name="COMPLETED", result=dict(name="SUCCESSFUL")))


@pytest.mark.asyncio
async def test_verified_history_and_lost_response(monkeypatch, settings):
    cloud = Cloud()
    settings.bitbucket_api_token = SecretStr("fixture")
    api = Deployments(PROXY, settings, httpx.MockTransport(cloud))
    monkeypatch.setattr(deployments, "PROXY_FILES", {k: sha256(v).hexdigest() for k, v in cloud.files.items()})
    with pytest.raises(Blocked, match="first manual"):
        await api.preflight("5" * 40)
    legacy, old, current = map(cloud.success, (1, 2, 3))
    for name in cloud.files:
        cloud.wrong = (legacy, name)
        assert [r.state for r in await api.history()] == ["success", "success", "incompatible"]
        with pytest.raises(Blocked, match="Incompatible"):
            await api.preflight(legacy)
    baseline = await api.preflight(old)
    assert baseline["sha"] == current
    target = "4" * 40
    run = await api.dispatch(target, branch="master")
    assert cloud.dispatched["commit"]["hash"] == target
    assert cloud.dispatched["selector"] == {"pattern": "deploy", "type": "custom"}
    assert await api.recover_proxy(target, baseline) is None
    assert await api.evidence(run, target) == (None, None)
    cloud.success(4)
    assert await api.recover_proxy(target, baseline) == run
    assert await api.evidence(run, target) == ("RELEASED", "d4")
    cloud.entries[0]["release"]["commit"]["hash"] = current
    assert await api.evidence(run, target) == ("UNKNOWN", "d4")
    cloud.wrong = "branch"
    with pytest.raises(ProviderError):
        await api.evidence(run, target)


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [False, True])
async def test_release_to_done_then_rollback(store, settings, tmp_path, monkeypatch, open_store, bot, automatic):
    await proxy_scenario(store, settings, tmp_path, monkeypatch, open_store, bot, automatic)


async def proxy_scenario(store, settings, tmp_path, monkeypatch, open_store, bot, automatic, edge=None):
    from dataclasses import replace
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock

    from harn import finalization, rebases, releases, rollback_runs
    from harn.deployments import Release, Run
    from harn.telegram import deliver_one
    from tests.fixtures import GIT_URLS, event
    from tests.test_rebases import begin, setup, verify
    from tests.test_recording import TOPIC
    from tests.test_release_runs import actor
    from tests.test_site_release import Site, project

    alias = "reverse-proxy"
    monkeypatch.delitem(GIT_URLS, "ui")
    monkeypatch.setitem(GIT_URLS, alias, PROXY.url)
    host = await setup(store, settings, tmp_path, monkeypatch, alias=alias, changed=(alias,), conflict=False)
    source = tmp_path / "source"
    if edge:
        edge.seed(source, host.remote)
    (source / "VERSION").write_text("0.3.0\n")
    git(source, "add", ".")
    git(source, "commit", "-m", "Install proxy")
    git(source, "push", host.remote, "master")
    site = Site(host, source)
    base = site.master
    entry = dict(url=PROXY.url, target_branch="master", release_versioning=POLICY)
    for module in (task_releases, releases):
        monkeypatch.setattr(module, "load_catalog", lambda *a, **kw: {alias: entry})
    for module in (task_releases, finalization):
        monkeypatch.setattr(module, "provider_for", lambda *a: site)
    for module in (task_releases, releases, rollback_runs):
        monkeypatch.setattr(module, "Deployments", lambda *a: site)
    site.for_environment = lambda env: site
    history = []

    async def preflight(sha):
        if not history:
            raise Blocked(deployments.FIRST_PROXY)
        return dict(sha=history[0].sha, branch="master", config="v1", state="success",
                    current=history[0].id, latest=history[0].id)

    async def deploy(sha, branch):
        assert branch == "master"
        n = len(history) + 1
        run = Run(str(UUID(int=n)), f"{PROXY.url}/pipelines/results/{n}")
        if edge:
            edge.activate(sha, run.id)
        history.insert(0, Release(str(n), sha, "success", datetime.now(UTC), "edge", pipeline=run.id))
        site.deployed.append(sha)
        return run

    async def evidence(run, sha):
        assert history[0].pipeline == run.id and history[0].sha == sha
        return "RELEASED", history[0].id

    site.preflight, site.dispatch, site.evidence = preflight, deploy, evidence
    site.history = AsyncMock(return_value=history)
    with pytest.raises(Blocked, match="first manual"):
        await task_releases.proposal(settings, await project(store))
    await deploy(base, "master")
    if automatic:
        await store.toggle_auto(replace(actor, update_id=8000), settings)
        await task_releases.check_automation(settings, store)
        bot.send_message.return_value = event(801, thread_id=TOPIC).message
        while await deliver_one(bot, store):
            pass
    else:
        await begin(store, settings, site, "s")
    await rebases.poll(settings, store)
    check = await verify(store)
    for _ in range(3):
        await rebases.poll(settings, store)
    assert site.master == base and site.release_version_passed.await_count
    assert git(site.remote, "show", check.sha + ":VERSION") == "0.4.0"
    site.release_version_passed.return_value = True
    await rebases.poll(settings, store)
    await task_releases.check_releases(settings, store)
    merge = site.master
    assert merge != base and (await project(store)).state == "MERGED"
    await store.engine.dispose()
    store = await open_store()
    await task_releases.check_releases(settings, store)
    assert site.deployed == [base]
    if edge:
        edge.tag(merge)
    else:
        git(site.remote, "tag", "v0.4.0", merge)
    await task_releases.check_releases(settings, store)
    await task_releases.check_releases(settings, store)
    assert (await project(store)).state == "RELEASED"
    monkeypatch.setattr(finalization, "sync_specs", AsyncMock(return_value="Synced"))
    monkeypatch.setattr(finalization, "clean_workspace", AsyncMock(return_value="Cleaned"))
    for _ in range(4):
        await finalization.finalize_one(settings, store)
    async with store.engine.connect() as conn:
        assert (await conn.exec_driver_sql("SELECT state FROM tasks WHERE id=11")).scalar() == "DONE"
    text, markup = await releases.propose(store, actor, alias, PROXY, history, "", settings)
    assert "Confirm rollback" in text
    token = json.loads(markup)["inline_keyboard"][0][0]["callback_data"].split(":")[-1]
    await releases.decide(settings, store, actor, token, True)
    await store.engine.dispose()
    store = await open_store()
    await rollback_runs.check_rollbacks(settings, store)
    assert site.deployed == [base, merge, base]
    async with store.engine.connect() as conn:
        assert (await conn.exec_driver_sql("SELECT state FROM rollbacks")).scalar() == "success"
    plan = versions.read_plan(PROXY, POLICY, site.master, "feat: New route", settings=settings)
    assert plan["version"] == "0.5.0"
    if edge:
        git(source, "switch", "-c", "next-release")
        head = versions.prepare(source, PROXY, plan, merge)
        git(source, "switch", "master")
        git(source, "merge", "--no-ff", "-m", "Next release", head)
        git(source, "push", site.remote, "master")
        edge.tag(site.master)
        await deploy(site.master, "master")
        assert git(site.remote, "rev-parse", "v0.5.0") == history[0].sha
