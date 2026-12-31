import asyncio
import json
import sqlite3
from base64 import b64encode
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import pytest_asyncio
from pydantic import SecretStr

from harn import artifact_deletion, artifact_runs, release_runs
from harn import task_releases as releases
from harn.deployments import Deployments
from harn.git_providers import provider_for
from harn.git_urls import Repository
from harn.interfaces import Blocked, ProviderError
from harn.revision_labels import display_commits
from harn.telegram import handle_update
from tests.fixtures import CATALOG, event, release_event
from tests.test_publication import Remotes, verified
from tests.test_recording import TOPIC
from tests.test_release_providers import Remote
from tests.test_release_runs import actor
from tests.test_releases import A, B, C

pytestmark = pytest.mark.asyncio
D = "d" * 40
NOW = "2026-12-20T10:00:00Z"
DEPLOY = Path(".github/workflows/deploy.yml").read_bytes()
UPDATED_DEPLOY = DEPLOY + b"\n# Updated deployment description\n"


async def test_short_commit_display_preserves_links_and_checksums():
    checksum = "a" * 64
    link = f"https://github.com/example/project/commit/{A}"
    assert display_commits(f"Commit: {A}\n{link}\nSHA-256: {checksum}") == f"Commit: {A[:7]}\n{link}\nSHA-256: {checksum}"
    changed = A[:7] + "d" * 33
    with pytest.raises(Blocked, match="same short label") as error:
        releases.compare({"master": A}, {"master": changed})
    assert A not in str(error.value) and changed not in str(error.value)


class Service(Remote):
    def __init__(self, p):
        super().__init__(p.alias == "api")
        self.repo = Repository.parse(p.repository)
        self.source = self.repo.path
        self.p = p
        self.parents = [A, p.sha]
        self.dispatches = []
        self.current = A
        self.deployment_id = 10
        self.report = "success"
        self.result = "success"
        self.environment = "staging"
        self.configured = True
        self.workflows = {}
        self.workflow_reads = []
        self.busy = False
        self.lose = False
        self.wrong_sha = False
        self.count_requests = 0
        self.tags = {}
        self.transport = httpx.MockTransport(self)

    def pull(self):
        data = super().pull()
        if self.github:
            data["head"].update(ref=self.p.source, sha=self.p.sha)
        else:
            data["source"].update(branch=dict(name=self.p.source), commit=dict(hash=self.p.sha))
            data["links"]["html"]["href"] = self.p.pr_url
        return data

    def __call__(self, req):
        path = req.url.path
        if path.endswith(("/pulls", "/pullrequests")):
            assert req.url.params["state"] == ("open" if self.github else "OPEN")
            rows = [] if self.merged else [self.pull()]
            return httpx.Response(200, json=rows if self.github else dict(values=rows))
        if path.endswith("/tags"):
            entries = [dict(name=tag, commit=dict(sha=sha)) if self.github else
                       dict(name=tag, target=dict(type="commit", hash=sha)) for tag, sha in self.tags.items()]
            return httpx.Response(200, json=entries if self.github else dict(values=entries))
        if "/git/ref/tags/" in path:
            tag = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=dict(ref=f"refs/tags/{tag}", object=dict(type="commit", sha=self.tags[tag])))
        if "/pulls/" in path or "/pullrequests/" in path or path.endswith("/branches/master") or path.endswith("/" + C):
            response = super().__call__(req)
            if req.method != "GET" and self.status in (200, 202):
                self.merged = True
                self.tip = C
            return response
        if "/compare/" in path or "/merge-base/" in path:
            base = path.split("/")[-1].split(".")[0]
            sha = A if base == B else base
            return httpx.Response(200, json=dict(merge_base_commit=dict(sha=sha), hash=sha))
        if path.endswith("/commits"):
            self.count_requests += 1
            return httpx.Response(503)
        n = len(self.dispatches)
        url = f"https://github.com/{self.repo.path}/actions/runs/{n}"
        def ok(**data):
            return httpx.Response(200, json=data)
        if req.method == "POST":
            data = json.loads(req.content)
            if self.github:
                assert data["ref"] == "master"
                sha = data["inputs"]["version"]
            else:
                assert data["target"]["selector"]["pattern"] == "deploy"
                sha = data["target"]["commit"]["hash"]
            self.dispatches.append(sha)
            if self.lose:
                raise httpx.ReadTimeout("lost")
            if self.github:
                return ok(workflow_run_id=n + 1)
            return httpx.Response(201, json=dict(uuid=str(UUID(int=n+1)), build_number=n+1))
        if path.endswith("/deployments"):
            rows = []
            for i in ([n, 0] if n else [0]):
                sha = (B if self.wrong_sha else self.dispatches[-1]) if i else self.current
                env = self.environment if i else "staging"
                if self.github:
                    rows.append({"id": i + self.deployment_id, "sha": sha, "environment": env, "created_at": NOW})
                else:
                    state = dict(name="COMPLETED", status=dict(name="SUCCESSFUL" if not i or self.report=="success" else "FAILED"))
                    rows.append(dict(uuid=str(i+10), environment=dict(name=env), state=state, created_on=NOW,
                                     release=dict(commit=dict(hash=sha), pipeline=dict(uuid=str(UUID(int=i))))))
            return httpx.Response(200, json=rows if self.github else dict(values=rows))
        if path.endswith("/statuses"):
            old = path.endswith(f"/{self.deployment_id}/statuses")
            return httpx.Response(200, json=[dict(state="success" if old else self.report,
                                                  log_url=url.rsplit("/", 1)[0]+"/950" if old else url)])
        if path.endswith("deploy.yml"):
            if not self.configured:
                return httpx.Response(404)
            if "/contents/" not in path:
                return ok(state="active", path=".github/workflows/deploy.yml")
            ref = req.url.params["ref"]
            self.workflow_reads.append(ref)
            source = self.workflows.get(self.tip if ref == "master" else ref, DEPLOY)
            if isinstance(source, int):
                return httpx.Response(source)
            return ok(content=b64encode(source).decode())
        if path.endswith("pipelines.yml"):
            value = "deploy" if self.configured else "other"
            return httpx.Response(200, text=f"pipelines: {{custom: {{{value}: [{{step: {{deployment: staging}}}}]}}}}")
        if path.endswith("/runs") or path.endswith("/pipelines"):
            run = dict(state=dict(name="IN_PROGRESS"), target=dict(selector=dict(pattern="deploy")), status="queued")
            return ok(workflow_runs=[run] if self.busy else [], values=[run] if self.busy else [])
        if "/actions/runs/" in path:
            return ok(id=n, html_url=url, status="completed", conclusion=self.result,
                      repository=dict(full_name=self.repo.path), event="workflow_dispatch", path=".github/workflows/deploy.yml")
        if "/pipelines/" in path:
            return ok(uuid=str(UUID(int=n)), build_number=n, repository=dict(full_name=self.repo.path),
                      target=dict(commit=dict(hash=self.dispatches[-1]), selector=dict(pattern="deploy")),
                      state=dict(name="COMPLETED", result=dict(name="SUCCESSFUL" if self.result=="success" else "FAILED")))
        assert path.endswith(self.repo.path)
        return ok(default_branch="master", mainbranch=dict(name="master"))


@pytest_asyncio.fixture
async def services(store, settings, tmp_path, db_path, monkeypatch):
    settings.github_token = SecretStr("api_secret")
    settings.github_git_token_path = tmp_path / "credential"
    settings.github_git_token_path.write_text("git_secret")
    settings.bitbucket_email = SecretStr("test@example.org")
    settings.bitbucket_api_token = SecretStr("another_secret")
    await verified(settings, store, tmp_path)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE project_bases SET branch='master'")
    await Remotes().run(store)
    with sqlite3.connect(db_path) as db:
        reply, markup = db.execute("SELECT reply,markup FROM publication_events").fetchone()
        assert "Release progress: 0/2" in reply and len(json.loads(markup)["inline_keyboard"]) == 2
        # A sanitized older task with a retargeted PR and no publication keyboard.
        db.execute("UPDATE tasks SET id=8 WHERE id=3")
        for table in ("publication_batches", "publications", "publication_events", "verification_requests",
                      "project_bases", "draft_runs"):
            db.execute(f"UPDATE {table} SET task_id=8 WHERE task_id=3")
        db.execute("UPDATE publications SET source='ai/task-8',target='develop' WHERE alias='api'")
        db.execute("UPDATE publications SET source='ai/task-8'")
        db.execute("UPDATE publication_events SET markup=NULL,next_attempt_at=NULL")
        db.execute("UPDATE draft_events SET next_attempt_at=NULL")
        db.execute("DELETE FROM release_progress WHERE task_id=3")
    async with store.engine.connect() as conn:
        hosts = {p.alias: Service(p) for p in await release_runs.published(conn, 8)}
    async def tip(api, source):
        svc = next(s for s in hosts.values() if s.repo == api.repository)
        return svc.tip if source == "master" else svc.p.sha
    monkeypatch.setattr(releases, "source_tip", tip)
    monkeypatch.setattr(releases, "load_catalog", lambda _, fresh: CATALOG)
    transports = {s.repo: s.transport for s in hosts.values()}
    monkeypatch.setattr(releases, "provider_for", lambda r, s: provider_for(r, s, transport=transports[r]))
    monkeypatch.setattr("harn.revision_labels.provider_for", lambda r, s: provider_for(r, s, transport=transports[r]))
    monkeypatch.setattr(releases, "Deployments", lambda r, s: Deployments(r, s, transports[r]))
    return hosts["api"], hosts["ui"]


async def preview(store, settings, svc, update=500, action="s"):
    msg = replace(actor, update_id=update)
    await releases.callback(settings, store, msg, action, str(svc.p.selection))
    async with store.engine.connect() as conn:
        row = (await conn.exec_driver_sql("SELECT * FROM processed_updates WHERE update_id=?", (update,))).one()
        return row.reply, json.loads(row.markup)["inline_keyboard"][0][0]["callback_data"][6:]


@pytest.mark.parametrize("index", [0, 1])
async def test_identical_rebase_preview(store, settings, services, index):
    svc = services[index]
    svc.base = svc.tip = svc.p.sha
    text, _ = await preview(store, settings, svc, action="b")
    assert "0 behind / 0 ahead\n\nNo rebase needed." in text
    assert "Old dest" not in text and svc.count_requests == 0


@pytest.mark.parametrize("index", [0, 1])
async def test_optional_counts_and_full_rebase_revisions(store, settings, services, index):
    svc = services[index]
    svc.tags["v2.0.0"] = A
    text, token = await preview(store, settings, svc, action="b")
    assert f"Current master: v2.0.0 ({A[:7]})" in text and A not in text
    assert "behind/ahead unavailable" in text and "Old dest" not in text
    assert "No rebase needed" in text
    saved = json.loads((await release_runs.pending(store, actor, token)).snapshot)
    assert saved["master"] == A and saved["head"] == svc.p.sha and "counts" not in saved
    assert "cancelled" in await releases.callback(settings, store, actor, "x", token)
    _, token = await preview(store, settings, svc, 501)
    svc.base = svc.tip = A[:7] + "d" * 33
    with pytest.raises(Blocked, match="Master changed"):
        await releases.callback(settings, store, actor, "c", token)
    assert not await release_runs.pending(store, actor, token)
    _, token = await preview(store, settings, svc, 502, action="b")
    assert "cancelled" in await releases.callback(settings, store, actor, "x", token)
    assert svc.count_requests == (0 if svc.github else 2)
    assert not svc.writes and not svc.dispatches


async def start(store, settings, svc, update=500):
    text, key = await preview(store, settings, svc, update)
    assert "requested" in await releases.callback(settings, store, actor, "c", key)
    assert "unavailable" in await releases.callback(settings, store, actor, "c", key)
    return text


@pytest.mark.parametrize("first", ["pending", "conflicting", "timeout", "unavailable", "tagless", "historical"])
async def test_external_versioned_release_checks_exact_tag_after_restart(
    store, settings, services, open_store, db_path, monkeypatch, first
):
    gh, _ = services
    gh.merged, gh.tip = True, D
    tag = "release/2026.12"
    version = None if first == "historical" else {
        "policy": "calendar-v1", "version": "2026.12", "tag": None if first == "tagless" else tag,
    }
    monkeypatch.setattr(releases, "release_policy", lambda api, repo: "calendar-v1")

    def merged_plan(repo, policy, master, evidence, *, merge, parent, settings):
        assert (repo, policy, master, merge, parent) == (gh.repo, "calendar-v1", D, C, A)
        return version

    monkeypatch.setattr(releases.versioning, "read_plan", merged_plan)
    state = first

    def target(repo, expected, settings):
        assert repo == gh.repo and expected == tag
        if state == "unavailable":
            raise releases.WorkspaceError("Not reachable")
        return {"matching": C, "conflicting": D}.get(state)

    monkeypatch.setattr(releases.versioning, "tag_target", target)
    text = await start(store, settings, gh)
    if first in ("tagless", "historical"):
        await releases.check_releases(settings, store)
        assert gh.dispatches == [D] and not gh.writes
        assert "Expected tag" not in text
        return
    assert f"Release version: 2026.12 · Expected tag: {tag}" in text and "proven merge" in text
    await releases.check_releases(settings, store)
    assert not gh.dispatches and not gh.writes
    if first == "timeout":
        with sqlite3.connect(db_path) as db:
            db.execute("UPDATE release_attempts SET updated_at=datetime('now','-10 minutes')")
        await releases.check_releases(settings, store)
    if first in ("timeout", "conflicting"):
        with sqlite3.connect(db_path) as db:
            phase, merge, candidate, reason = db.execute(
                "SELECT phase,merge_sha,candidate,reason FROM release_attempts"
            ).fetchone()
        assert (phase, merge, candidate) == ("FAILED", C, C)
        assert tag in reason and C in reason
    else:
        with sqlite3.connect(db_path) as db:
            assert not db.execute("SELECT 1 FROM release_events WHERE event_key LIKE 'tag-wait:%'").fetchone()
            notice, = db.execute("SELECT reason FROM release_attempts").fetchone()
            assert db.execute("SELECT stage FROM release_tracks").fetchone() == ("tag",)
        assert tag in notice and "Deployment has not started" in notice
    await store.engine.dispose()
    store = await open_store()
    state = "matching"
    if first in ("timeout", "conflicting"):
        monkeypatch.setattr(releases.versioning, "read_plan", lambda *args, **kwargs: pytest.fail("Replanned tag"))
        text = await start(store, settings, gh, 501)
        assert "No merge will occur" in text
    for _ in range(3):
        await releases.check_releases(settings, store)
    assert gh.dispatches == [C] and not gh.writes


async def test_restart_retry(store, settings, services, open_store, db_path):
    gh, bb = services
    gh.merged, gh.tip = True, D
    gh.tags["v1.2.3"] = D
    text, key = await preview(store, settings, gh)
    assert text.endswith(f"Already merged. No rebase needed. Deploy current master at v1.2.3 ({D[:7]}), including later changes. No merge will occur.")
    assert D not in text
    gh.tags["v1.2.4"] = D
    await releases.callback(settings, store, actor, "c", key)
    bb.status = 202
    await start(store, settings, bb, 501)
    await releases.check_releases(settings, store)
    assert gh.dispatches == [D] and not gh.writes
    assert bb.dispatches == [C] and len(bb.writes) == 1
    await store.engine.dispose()
    store = await open_store()
    bb.report = bb.result = "failure"
    await releases.check_releases(settings, store)
    async with store.engine.connect() as conn:
        rows = await release_runs.published(conn, 8)
        assert [p.state for p in rows] == ["RELEASED", "FAILED"]
        assert "1/2" in release_runs.progress(rows)
        assert (await conn.exec_driver_sql("SELECT step FROM finalization_steps")).scalars().all() == ["branch:api"]
    bb.tip = D
    bb.report = bb.result = "success"
    text = await start(store, settings, bb, 502)
    assert f"Current master: {D[:7]}\n" in text
    assert text.endswith(f"No rebase needed. Retry deployment of {C[:7]}. No merge will occur.")
    await releases.check_releases(settings, store)
    await releases.check_releases(settings, store)
    assert bb.dispatches == [C, C] and len(bb.writes) == 1
    task = await store.task(-42, TOPIC)
    assert task.state == "RELEASED" and task.artifact_state == "pending" and task.artifact_links == []
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM release_events").fetchone() == (6,)
        assert db.execute("SELECT task_id FROM cleanup_announcements").fetchall() == [(8,)]
        assert db.execute("SELECT target FROM publications WHERE alias='api'").fetchone() == ("develop",)
        assert db.execute("SELECT count(*) FROM release_attempts WHERE state='RELEASED'").fetchone() == (2,)
        [gh_notice] = db.execute("SELECT reply FROM release_events WHERE reply LIKE '%Released%Service: api%'").fetchone()
        assert f"v1.2.4 ({D[:7]})" in gh_notice and D not in gh_notice
        assert db.execute("SELECT step FROM finalization_steps ORDER BY step").fetchall() == [
            ("branch:api",), ("branch:ui",), ("spec",), ("workspace",),
        ]


async def test_delete_routes_active_partial_and_historical_releases(store, settings, services):
    gh, bb = services
    await handle_update(event(800, "/delete", thread_id=TOPIC), settings, store)
    async with store.engine.begin() as conn:
        token = (await conn.exec_driver_sql("""
            UPDATE artifact_prompts SET message_id=901,expires=unixepoch()+600 RETURNING token
        """)).scalar_one()
    await start(store, settings, gh)
    assert await artifact_runs.confirm(store.engine, replace(actor, update_id=801), 901, token, None) == (
        artifact_runs.UNAVAILABLE)
    await handle_update(event(802, "/delete", thread_id=TOPIC), settings, store)
    await releases.check_releases(settings, store)
    await releases.check_releases(settings, store)
    await handle_update(event(803, "/delete", thread_id=TOPIC), settings, store)
    await start(store, settings, bb, 501)
    await releases.check_releases(settings, store)
    await releases.check_releases(settings, store)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("DELETE FROM finalization_steps")
    await handle_update(event(804, "/delete", thread_id=TOPIC), settings, store)
    await handle_update(event(804, "/delete", thread_id=TOPIC), settings, store)
    async with store.engine.connect() as conn:
        replies = (await conn.exec_driver_sql("""
            SELECT reply,markup FROM processed_updates WHERE update_id IN (802,803,804) ORDER BY update_id
        """)).all()
        assert replies[0].reply == artifact_runs.PROTECTED
        assert "until all changed projects are released" in replies[1].reply
        assert "release cleanup: pending" in replies[2].reply
        assert all(row.markup is None for row in replies)
        assert (await conn.exec_driver_sql("SELECT count(*) FROM finalization_steps")).scalar_one() == 4


async def test_discard_wins_admission_race(store, settings, services, monkeypatch):
    service, _ = services
    _, release_token = await preview(store, settings, service)
    await handle_update(event(800, "/delete", thread_id=TOPIC), settings, store)
    async with store.engine.begin() as conn:
        discard_token = (await conn.exec_driver_sql("""
            UPDATE artifact_prompts SET message_id=901,expires=unixepoch()+600 RETURNING token
        """)).scalar_one()

    async def idle(_):
        return None

    assert "queued" in await artifact_runs.confirm(store.engine, replace(actor, update_id=801), 901, discard_token, idle)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        assert await release_runs.consume_locked(conn, actor, release_token, True) is None
        assert (await conn.exec_driver_sql("SELECT count(*) FROM release_attempts")).scalar_one() == 0
    service.merged, service.tip = True, D
    adapters = {svc.repo: svc.transport for svc in services}
    monkeypatch.setattr(artifact_deletion, "provider_for", lambda r, s: provider_for(r, s, transport=adapters[r]))
    assert await artifact_deletion.cleanup_one(settings, store)
    async with store.engine.connect() as conn:
        assert await artifact_runs.job_state(conn, 8) == "protected"
        assert not await release_runs.discard_accepted(conn, 8)


async def test_both_open(store, settings, services, db_path):
    gh, bb = services
    await asyncio.gather(start(store, settings, gh), start(store, settings, bb, 501))
    for row in await release_runs.active(store, -42):
        await releases.check(settings, store, row)
    gh.tip = D
    await releases.check_releases(settings, store)
    assert all(len(s.writes) == 1 and s.dispatches == [C] for s in services)
    await asyncio.gather(*(releases.check_releases(settings, store) for _ in range(2)))
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM cleanup_announcements WHERE task_id=8").fetchone() == (1,)


@pytest.mark.parametrize("blocker", [None, "warning", "checks", "busy"])
async def test_automatic_release_is_per_service_and_recovers(store, settings, services, open_store, db_path, blocker):
    gh, bb = services
    if blocker == "warning":
        gh.current = B
    if blocker == "checks":
        gh.ready = False
    if blocker == "busy":
        async with store.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            assert await release_runs.reserve(conn, release_runs.service(gh.p.repository), "other-operation")
    await releases.check_automation(settings, store)
    assert not await release_runs.active(store, -42)
    await store.toggle_auto(replace(actor, update_id=601), settings)
    await asyncio.gather(releases.check_automation(settings, store), releases.check_automation(settings, store))
    attempts = await release_runs.active(store, -42)
    assert {attempt.alias for attempt in attempts} == ({"api", "ui"} if blocker is None else {"ui"})
    assert all(attempt.phase == "CONFIRMED" and attempt.automation_id for attempt in attempts)
    assert not any(svc.writes or svc.dispatches for svc in services)
    await store.toggle_auto(replace(actor, update_id=602), settings)
    await store.engine.dispose()
    store = await open_store()
    for _ in range(3):
        await releases.check_releases(settings, store)
    assert (len(bb.writes), bb.dispatches) == (1, [C])
    assert (len(gh.writes), gh.dispatches) == ((0, []) if blocker else (1, [C]))
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT state FROM tasks WHERE id=8").fetchone() == (("IMPLEMENTED" if blocker else "RELEASED"),)
        assert db.execute("SELECT count(*) FROM release_previews WHERE automation_id IS NOT NULL AND origin_update IS NULL").fetchone() == (len(attempts),)
        if blocker:
            assert db.execute("SELECT 1 FROM release_events WHERE event_key LIKE 'auto-%:8:api'").fetchone()


async def test_automatic_stale_plan_stops_without_replanning(store, settings, services, db_path):
    gh, bb = services
    bb.ready = False
    await store.toggle_auto(replace(actor, update_id=601), settings)
    await releases.check_automation(settings, store)
    gh.current = B
    await releases.check_releases(settings, store)
    gh.current = A
    await releases.check_automation(settings, store)
    assert not gh.writes and not gh.dispatches
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT state FROM release_attempts WHERE alias='api'").fetchall() == [("FAILED",)]


async def test_auto_off_during_provider_checks_prevents_admission(store, settings, services, monkeypatch):
    await store.toggle_auto(replace(actor, update_id=601), settings)
    checked, resume = asyncio.Event(), asyncio.Event()
    original = releases.proposal

    async def wait(*args, **kwargs):
        checked.set()
        await resume.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(releases, "proposal", wait)
    evaluation = asyncio.create_task(releases.check_automation(settings, store))
    await checked.wait()
    await store.toggle_auto(replace(actor, update_id=602), settings)
    resume.set()
    await evaluation
    assert not await release_runs.active(store, -42)
    assert not any(svc.writes or svc.dispatches for svc in services)


@pytest.mark.parametrize("replay", ["clean", "conflict-digest", "unavailable"])
async def test_automatic_replay_requires_a_clean_bound_plan(store, settings, services, db_path, monkeypatch, replay):
    gh, bb = services
    bb.ready = False
    original = releases.proposal

    async def behind(*args, **kwargs):
        data, api, live = await original(*args, **kwargs)
        return dict(data, action="update", current=False, replay=replay), api, live

    monkeypatch.setattr(releases, "proposal", behind)
    await store.toggle_auto(replace(actor, update_id=601), settings)
    await releases.check_automation(settings, store)
    with sqlite3.connect(db_path) as db:
        rows = db.execute("SELECT r.phase,p.snapshot,p.automation_id FROM rebases r JOIN release_previews p USING(token)").fetchall()
        if replay == "clean":
            [(phase, snapshot, grant)] = rows
            assert phase == "PREPARING" and grant
            assert json.loads(snapshot)["head"] == gh.p.sha
        else:
            assert not rows
            assert "conflicting or inconclusive" in db.execute(
                "SELECT reply FROM release_events WHERE event_key='auto-blocked:8:api'"
            ).fetchone()[0]
    assert not any(svc.writes or svc.dispatches for svc in services)


async def test_access_stale_cancel(store, settings, services, db_path, monkeypatch, bot):
    gh, bb = services
    gh.current = B
    text, key = await preview(store, settings, gh)
    assert text == (
        "Confirm release\n\nTask: #8\nService: api\nEnvironment: staging\nRelease versioning is not configured for this project.\n"
        f"Pull request: #7 {gh.p.pr_url}\n"
        f"Branch: ai/task-8 → master\nVerified commit: {gh.p.sha[:7]}\n"
        f"Current master: {A[:7]}\nCurrent staging: {B[:7]}\n\n"
        "No rebase needed.\n\nNext steps\n1. Merge into master after required checks pass\n2. Deploy the merge commit to staging\n"
        "⚠️ Deployment could remove changes from the current staging revision."
    )
    keyboard = json.loads(releases.confirmation(key))["inline_keyboard"]
    for i, kwargs in enumerate((dict(topic=12), dict(actor=8), dict(is_bot=True)), 100):
        await handle_update(release_event(i, "rel:x:"+key, keyboard, **dict({"topic":TOPIC}, **kwargs)), settings, store, bot)
    assert await release_runs.pending(store, actor, key)
    await handle_update(release_event(600, "rel:x:"+key, keyboard, topic=TOPIC), settings, store, bot)
    assert not await release_runs.pending(store, actor, key)
    _, key = await preview(store, settings, gh, 501)
    gh.current = A
    with pytest.raises(Blocked):
        await releases.callback(settings, store, actor, "c", key)
    assert not gh.writes and not gh.dispatches
    monkeypatch.setattr(releases, "load_catalog", lambda _, fresh: pytest.fail("offline"))
    for i, command in enumerate(("/status", "/details"), 700):
        await handle_update(event(i, command, thread_id=TOPIC), settings, store)
    with sqlite3.connect(db_path) as db:
        replies = db.execute("SELECT reply,markup FROM processed_updates WHERE update_id>=700 ORDER BY update_id").fetchall()
        assert "0/2" in replies[0][0] and "PENDING" in replies[1][0] and "Release api" in replies[1][1]


async def test_preflight(store, settings, services):
    for svc in services:
        svc.configured = False
        with pytest.raises(Blocked):
            await preview(store, settings, svc)
        svc.configured = True
        svc.busy = True
        with pytest.raises(Blocked):
            await preview(store, settings, svc)
        assert not svc.writes and not svc.dispatches


@pytest.mark.parametrize("automatic", [False, True])
async def test_release_workflow_change_across_restart(store, settings, services, open_store, db_path, automatic):
    gh, bb = services
    gh.workflows = {gh.p.sha: UPDATED_DEPLOY, C: UPDATED_DEPLOY}
    if automatic:
        bb.ready = False
        await store.toggle_auto(replace(actor, update_id=601), settings)
        await releases.check_automation(settings, store)
    else:
        await start(store, settings, gh)
    for phase in ("CONFIRMED", "MERGING"):
        row, = await release_runs.active(store, -42)
        assert row.phase == phase
        await releases.check(settings, store, row)
    assert gh.merged and not gh.dispatches
    assert gh.p.sha in gh.workflow_reads
    gh.workflow_reads.clear()
    await store.engine.dispose()
    store = await open_store()
    for _ in range(3):
        await releases.check_releases(settings, store)
    assert set(gh.workflow_reads) == {gh.p.sha, C, "master"}
    assert len(gh.writes) == 1 and gh.dispatches == [C]
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT state,candidate FROM release_attempts").fetchall() == [("RELEASED", C)]


@pytest.mark.parametrize("source", [404, 503, b"invalid: [", DEPLOY.replace(b"workflow_dispatch:", b"push:"),
                                    DEPLOY.replace(b"type: string", b"type: boolean")])
async def test_unusable_pr_workflow_blocks_merge(store, settings, services, source):
    gh, _ = services
    await start(store, settings, gh)
    gh.workflows[gh.p.sha] = source
    await releases.check_releases(settings, store)
    assert not gh.writes and not gh.dispatches
    async with store.engine.connect() as conn:
        state, reason = (await conn.exec_driver_sql("SELECT state,reason FROM release_attempts")).one()
    assert state == "FAILED" and "workflow" in reason.lower()


@pytest.mark.parametrize("change", ["merge", "branch", "revert", "staging", "redeploy", "unavailable"])
async def test_only_verified_workflow_change_can_deploy(store, settings, services, change):
    gh, _ = services
    gh.workflows = {gh.p.sha: UPDATED_DEPLOY, C: UPDATED_DEPLOY}
    await start(store, settings, gh)
    row, = await release_runs.active(store, -42)
    await releases.check(settings, store, row)
    if change == "merge":
        gh.workflows[C] = DEPLOY
        gh.tip = D
        gh.workflows[D] = UPDATED_DEPLOY
    elif change in ("branch", "revert"):
        gh.tip = D
        gh.workflows[D] = DEPLOY if change == "revert" else DEPLOY + b"\n# Unrelated edit\n"
    elif change == "unavailable":
        gh.workflows[C] = 503
    elif change == "redeploy":
        gh.deployment_id += 1
    else:
        gh.current = B
    await releases.check_releases(settings, store)
    assert len(gh.writes) == 1 and not gh.dispatches
    async with store.engine.connect() as conn:
        state, reason = (await conn.exec_driver_sql("SELECT state,reason FROM release_attempts")).one()
    assert state == "FAILED"
    assert ("staging" if change in ("staging", "redeploy") else "workflow") in reason.lower()


async def test_workflow_change_before_confirmation_still_requires_review(store, settings, services):
    gh, _ = services
    gh.workflows[gh.p.sha] = UPDATED_DEPLOY
    _, key = await preview(store, settings, gh)
    gh.workflows[A] = UPDATED_DEPLOY
    with pytest.raises(Blocked, match="workflow changed"):
        await releases.callback(settings, store, actor, "c", key)
    assert not gh.writes and not gh.dispatches


async def test_workflow_mismatch_retry_uses_fresh_review_without_merging_again(store, settings, services):
    gh, _ = services
    gh.workflows = {gh.p.sha: UPDATED_DEPLOY, C: UPDATED_DEPLOY}
    await start(store, settings, gh)
    row, = await release_runs.active(store, -42)
    await releases.check(settings, store, row)
    gh.tip = D
    await releases.check_releases(settings, store)
    assert not gh.dispatches
    gh.workflow_reads.clear()
    assert "Retry deployment" in await start(store, settings, gh, 501)
    await releases.check_releases(settings, store)
    assert set(gh.workflow_reads) == {"master"}
    assert len(gh.writes) == 1 and gh.dispatches == [C]


async def test_uncertain(store, settings, services, open_store):
    gh, bb = services
    gh.status = 0
    bb.lose = True
    await start(store, settings, gh)
    await start(store, settings, bb, 501)
    store = await open_store()
    await releases.check_releases(settings, store)
    async with store.engine.connect() as conn:
        reports = (await conn.exec_driver_sql("SELECT reply FROM release_events WHERE reply LIKE '%Outcome unknown%'")).scalars().all()
    assert len(reports) == 2
    assert any("Merge outcome uncertain" in r and "Deployment did not start" in r for r in reports)
    assert any("Deployment outcome uncertain" in r and "PR merged" in r for r in reports)
    assert all("Do not retry" in r and "secret" not in r and "/details" not in r for r in reports)
    await handle_update(event(899, "/delete", thread_id=TOPIC), settings, store)
    async with store.engine.connect() as conn:
        assert (await conn.exec_driver_sql("SELECT reply FROM processed_updates WHERE update_id=899")).scalar_one() == (
            artifact_runs.PROTECTED)
    gh.merged, gh.tip = True, C
    await releases.check_releases(settings, store)
    gh.report = "in_progress"
    await releases.check_releases(settings, store)
    assert len(await release_runs.active(store, -42)) == 2
    gh.report = "success"
    gh.wrong_sha = True
    await releases.check_releases(settings, store)
    assert all(a.state == "UNKNOWN" for a in await release_runs.active(store, -42))
    gh.wrong_sha = False
    gh.environment = "production"
    await releases.check_releases(settings, store)
    assert len(await release_runs.active(store, -42)) == 2
    gh.environment = "staging"
    await releases.check_releases(settings, store)
    unresolved, = await release_runs.active(store, -42)
    assert unresolved.alias == "ui" and unresolved.state == "UNKNOWN"
    assert all(len(s.writes) == 1 and s.dispatches == [C] for s in services)


async def test_wrong_parents(store, settings, services):
    for i, svc in enumerate(services):
        await start(store, settings, svc, 500+i)
        svc.parents.reverse()
    await releases.check_releases(settings, store)
    assert all(not s.dispatches for s in services)
    assert all(a.state == "UNKNOWN" for a in await release_runs.active(store, -42))


async def test_denied_empty_and_superseded(store, settings, services, monkeypatch):
    from unittest.mock import AsyncMock

    from harn.interfaces import Failure
    gh, bb = services
    with monkeypatch.context() as patch:
        patch.setattr(Deployments, "history", AsyncMock(return_value=[]))
        with pytest.raises(Blocked, match="No successful"):
            await preview(store, settings, gh)
        patch.setattr(Deployments, "history", AsyncMock(side_effect=ProviderError(bb.repo.host, "read", Failure.DENIED)))
        with pytest.raises(ProviderError, match="denied"):
            await preview(store, settings, bb)
    _, token = await preview(store, settings, gh)
    settings.allowed_user_ids = frozenset({8})
    for verb in ("x", "c"):
        assert await releases.callback(settings, store, actor, verb, token) == releases.STALE
    assert await release_runs.pending(store, actor, token)
    settings.allowed_user_ids = frozenset({7})
    saved = json.loads((await release_runs.pending(store, actor, token)).snapshot)
    assert saved["head"] == gh.p.sha and saved["master"] == A and saved["staging"]["sha"] == A
    gh.base = gh.tip = A[:7] + "d" * 33
    with pytest.raises(Blocked, match="Master changed"):
        await releases.callback(settings, store, actor, "c", token)
    assert not await release_runs.pending(store, actor, token)
    _, token = await preview(store, settings, bb, 501)
    monkeypatch.setattr(releases, "load_catalog", lambda _, fresh: {"ui": {"url": "https://github.com/team/app"}})
    with pytest.raises(Blocked):
        await releases.callback(settings, store, actor, "c", token)
    assert all(not s.dispatches and not s.writes for s in services)


async def test_interrupted_dispatch(store, settings, services, open_store, monkeypatch):
    from harn import reconcile_release
    gh, bb = services
    await start(store, settings, gh)
    await start(store, settings, bb, 501)
    for row in await release_runs.active(store, -42):
        await releases.check(settings, store, row)
    # Simulate a lost merge response before MERGED is journaled.
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE release_attempts SET merge_sha=NULL")
    store = await open_store()
    for row in await release_runs.active(store, -42):
        await releases.check(settings, store, row)
    for row in await release_runs.active(store, -42):
        assert row.phase == "MERGED"
        await release_runs.advance(store, row, "DEPLOYING")
    # A crash before POST looks identical to one after provider acceptance.
    gh.dispatches.append(C)
    store = await open_store()
    await releases.check_releases(settings, store)
    rows = await release_runs.active(store, -42)
    assert len(rows) == 2 and all(a.state == "UNKNOWN" for a in rows)
    assert not bb.dispatches and gh.dispatches == [C]
    monkeypatch.setattr(reconcile_release, "Deployments", releases.Deployments)
    attempt = next(a for a in rows if a.alias == "api")
    gh.wrong_sha = True
    with pytest.raises(Blocked):
        await reconcile_release.reconcile(settings, store, attempt.id, "1")
    gh.wrong_sha = False
    await reconcile_release.reconcile(settings, store, attempt.id, "1")
    await releases.check_releases(settings, store)
    assert [a.alias for a in await release_runs.active(store, -42)] == ["ui"]
    assert gh.dispatches == [C] and not bb.dispatches


async def test_outbox_restart(store, settings, services, bot, open_store):
    from aiogram.exceptions import TelegramNetworkError
    from aiogram.methods import SendMessage

    from harn.telegram import deliver_one
    gh, _ = services
    await start(store, settings, gh)
    await releases.check_releases(settings, store)
    await releases.check_releases(settings, store)
    while (await store.next_reply(0)).source != "release_progress":
        assert await deliver_one(bot, store)
    bot.send_message.side_effect = TelegramNetworkError(method=SendMessage(chat_id=-42, text=""), message="offline")
    await deliver_one(bot, store)
    store = await open_store()
    bot.send_message.side_effect = None
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE release_progress SET retry_at=0")
    assert await deliver_one(bot, store)
    sent = bot.send_message.await_args.kwargs
    assert sent["message_thread_id"] == TOPIC and sent["chat_id"] == -42
    assert "Released" in sent["text"] and "1/2" in sent["text"]
    assert "View deployment" in [button.text for button in sent["reply_markup"].inline_keyboard[0]]
    assert "Open /details" in sent["text"]
    assert gh.dispatches == [C] and len(gh.writes) == 1


@pytest.mark.parametrize("index", [0,1])
async def test_rebase_preflight(store, settings, services, index, monkeypatch):
    svc = services[index]
    async def behind(self, base, tip):
        return tip != svc.p.sha
    assert (await releases.proposal(settings,svc.p))[0]["action"] == "merge"
    svc.ready = False
    with pytest.raises(Blocked):
        await releases.proposal(settings,svc.p)
    monkeypatch.setattr(type(provider_for(svc.repo,settings)), "ancestor", behind)
    for svc.ready in (True,False):
        assert (await releases.proposal(settings,svc.p))[0]["action"] == "update"
    svc.configured = False
    assert (await releases.proposal(settings,svc.p,standalone=True))[0]["action"] == "rebase"
    svc.target = "develop"
    with pytest.raises(Blocked):
        await releases.proposal(settings,svc.p,standalone=True)
    svc.target = "master"
    async def unknown(*args):
        raise Blocked("Unknown tip")
    monkeypatch.setattr(releases,"source_tip",unknown)
    with pytest.raises(Blocked):
        await releases.proposal(settings,svc.p,standalone=True)


@pytest.mark.parametrize("standalone", [True, False])
async def test_destination_evidence(services, settings, monkeypatch, standalone):
    for svc in services:
        async def propose():
            return await releases.proposal(settings, svc.p, standalone=standalone)

        svc.base = D
        if standalone:
            data, _, live = await propose()
            assert data["current"] and live.destination == D and not live.ready
        else:
            with pytest.raises(Blocked, match="refresh"):
                await propose()
        svc.base = B
        with pytest.raises(Blocked, match="not an ancestor"):
            await propose()
        for svc.base in (None, "not-a-sha"):
            with pytest.raises(ProviderError, match="destination"):
                await propose()
        svc.base = A
        with monkeypatch.context() as patch:
            original = svc.pull
            patch.setattr(svc, "pull", lambda: dict(original(), draft=True))
            with pytest.raises(Blocked, match="draft"):
                await propose()
        with monkeypatch.context() as patch:
            async def moved(api, branch):
                return A if branch == "master" else D
            patch.setattr(releases, "source_tip", moved)
            with pytest.raises(Blocked, match="PR and verified head"):
                await propose()
        assert not svc.writes and not svc.dispatches


@pytest.mark.parametrize("index", [0, 1])
async def test_external_confirmation_compares_full_sha(store, settings, services, index):
    svc = services[index]
    original = svc.p.sha
    svc.p.sha = D
    text, key = await preview(store, settings, svc)
    assert f"Current branch: {D[:7]}" in text and D not in text
    data = json.loads((await release_runs.pending(store, actor, key)).snapshot)
    assert data["head"] == original and data["external_head"] == D
    svc.p.sha = D[:7] + "e" * 33
    with pytest.raises(Blocked, match="Task branch changed"):
        await releases.callback(settings, store, actor, "c", key)
    assert not await release_runs.pending(store, actor, key)
    assert not svc.dispatches and not svc.writes


async def test_missing_topic_release_cleanup_requires_confirmation(store, settings, services):
    from harn import finalization_runs, task_topics

    gh, bb = services
    await start(store, settings, gh)
    await releases.check_releases(settings, store)
    await releases.check_releases(settings, store)
    async with store.engine.begin() as conn:
        await task_topics.mark_missing(conn, -42, TOPIC)
    general = replace(actor, thread_id=1, update_id=900)
    await artifact_runs.request(store.engine, general, lost_id=8)
    async with store.engine.connect() as conn:
        assert (await conn.exec_driver_sql("SELECT reply FROM processed_updates WHERE update_id=900")).scalar_one() == (
            artifact_runs.PROTECTED)
    await start(store, settings, bb, 501)
    await releases.check_releases(settings, store)
    await releases.check_releases(settings, store)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE finalization_steps SET state='blocked' WHERE step='spec'")
    await artifact_runs.request(store.engine, replace(general, update_id=901), lost_id=8)
    async with store.engine.begin() as conn:
        assert (await conn.exec_driver_sql("SELECT state FROM finalization_steps WHERE step='spec'")).scalar_one() == "blocked"
        token = (await conn.exec_driver_sql("""
            UPDATE artifact_prompts SET message_id=902,expires=unixepoch()+600 WHERE update_id=901 RETURNING token
        """)).scalar_one()

    async def idle(task_id):
        assert task_id == 8

    assert await artifact_runs.confirm(store.engine, replace(general, update_id=903), 902, token, idle) == (
        "Release cleanup queued.")
    async with store.engine.begin() as conn:
        while row := await finalization_runs.pending(conn):
            await finalization_runs.finish(conn, row, "OK")
        assert (await conn.exec_driver_sql("SELECT reply FROM cleanup_receipts")).scalar_one() == (
            "Task #8 cleanup: complete.")
        assert not (await conn.exec_driver_sql("SELECT 1 FROM artifact_jobs")).first()


@pytest.mark.parametrize("problem", ["timeout", "conflict", "unavailable", "github"])
async def test_manual_tag_merge_recovery_and_mixed_cleanup(
    store, settings, services, db_path, monkeypatch, open_store, problem
):
    from unittest.mock import AsyncMock
    from harn import finalization, finalization_runs

    gh, bb = services
    gh.merged, gh.tip, gh.configured = True, D, False
    policy = "davo-tools-v1"
    monkeypatch.setitem(releases.versioning.POLICIES, gh.repo, {policy: releases.versioning.DavoToolsPolicy()})
    monkeypatch.setattr(releases, "release_policy", lambda api, repo: policy if repo == gh.repo else None)

    def merged_plan(repo, selected, master, evidence, *, merge, parent, settings):
        assert (repo, selected, master, merge, parent) == (gh.repo, policy, D, C, A)
        return dict(policy=policy, completion="tag", previous="1.7.1", version="1.7.2", tag="v1.7.2")

    def target(repo, tag, settings):
        assert (repo, tag) == (gh.repo, "v1.7.2")
        if problem == "unavailable":
            raise releases.WorkspaceError("Offline")
        return D if problem == "conflict" else None

    monkeypatch.setattr(releases.versioning, "read_plan", merged_plan)
    monkeypatch.setattr(releases.versioning, "tag_target", target)
    text = await start(store, settings, gh)
    assert "Already merged" in text and "staging" not in text
    if problem == "github":
        from harn.interfaces import Failure
        with monkeypatch.context() as offline:
            offline.setattr(releases, "inspect", AsyncMock(side_effect=ProviderError(
                gh.repo.host, "PR", Failure.TRANSPORT)))
            await releases.check_releases(settings, store)
    else:
        await releases.check_releases(settings, store)
    if problem == "timeout":
        with sqlite3.connect(db_path) as db:
            db.execute("UPDATE release_attempts SET updated_at=datetime('now','-6 minutes')")
        await releases.check_releases(settings, store)
    await store.engine.dispose()
    store = await open_store()
    monkeypatch.setattr(releases.versioning, "read_plan", lambda *a, **kw: pytest.fail("Replanned"))
    monkeypatch.setattr(releases.versioning, "tag_target", lambda *args: C)
    if problem not in ("unavailable", "github"):
        await handle_update(event(510, "/details", thread_id=TOPIC), settings, store)
        with sqlite3.connect(db_path) as db:
            text, markup = db.execute("SELECT reply,markup FROM processed_updates WHERE update_id=510").fetchone()
        assert "Retry tag verification" in markup and "v1.7.2" in text
        await releases.callback(settings, store, replace(actor, update_id=511), "s", str(gh.p.selection))
    await start(store, settings, bb, 512)
    await releases.check_releases(settings, store)
    async with store.engine.connect() as conn:
        projects = await release_runs.published(conn, 8)
        assert {p.state for p in projects} == {"RELEASED", "DEPLOYING"}
        assert release_runs.progress(projects).endswith("1/2")
        assert (await conn.exec_driver_sql("SELECT kind FROM finalization_steps")).scalars().all() == ["branch"]
    for i, command in enumerate(("/status", "/details"), 520):
        await handle_update(event(i, command, thread_id=TOPIC), settings, store)
        with sqlite3.connect(db_path) as db:
            reply, = db.execute("SELECT reply FROM processed_updates WHERE update_id=?", (i,)).fetchone()
        assert "1/2" in reply and "v1.7.2" in reply and C[:7] in reply
        assert "Deploying to staging" in reply
    await releases.check_releases(settings, store)
    assert not gh.writes and not gh.workflow_reads and not gh.dispatches and bb.dispatches == [C]
    async with store.engine.connect() as conn:
        _, text, markup = await finalization_runs.announcement(conn, 8)
        assert "RELEASED to staging" not in text and "v1.7.2" in text
        assert "View tag" in markup and "View deployment" in markup
    for name in ("clean_branch", "sync_specs", "clean_workspace"):
        monkeypatch.setattr(finalization, name, AsyncMock(return_value="Done"))
    for _ in range(4):
        assert await finalization.finalize_one(settings, store)
    assert (await store.task(-42, TOPIC)).state == "DONE"
