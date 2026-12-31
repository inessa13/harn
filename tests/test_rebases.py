"""Task 11 with a real disposable Git remote, simulated hosting, Codex and staging."""

import asyncio
import json
import os
import sqlite3
from dataclasses import replace
from time import time
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import docker
import pytest

from harn import rebase_agent, rebases, release_runs, release_versioning, task_releases
from harn.drafting import codex_command
from harn.git_transport import Branch, WorkspaceError
from harn.git_urls import Repository
from harn.interfaces import Blocked, Inspection, PullRequest, PullState, RunEvent
from harn.telegram import deliver_one, handle_update
from harn.verification import VerificationRuntime, reconcile
from harn.verification_runs import Result, VerificationQueue
from tests.fixtures import event
from tests.test_publication import Remotes, verified
from tests.test_rebase_git import git, repository
from tests.test_recording import TOPIC
from tests.test_release_runs import actor
from tests.test_release_versioning import metadata

pytestmark = pytest.mark.asyncio


class Host:
    def __init__(self, p, remote, master):
        self.repo = Repository.parse(p.repository)
        self.remote = remote
        self.master = master
        self.destination = master
        self.pr = PullRequest(self.repo, p.source, "master", 8, p.pr_url, PullState.OPEN, p.sha, p.approval)
        self.ready = True
        self.merges = []
        self.deployments = []
        self.workflow_checks = []
        self.reported = None

    def resolve_branch(self, source):
        return Branch(source, git(self.remote, "rev-parse", source))

    async def find_pull_request(self, source, target, *, open_only):
        assert open_only and source == self.p.source and target == "master"
        if not self.merges and self.pr.state == PullState.OPEN:
            return replace(self.pr, sha=self.reported or self.resolve_branch(source).sha)

    async def inspect_pull(self, number):
        assert number == self.pr.number
        tip = self.reported or self.resolve_branch(self.pr.source).sha
        pr = replace(self.pr, sha=tip)
        if self.merges:
            return Inspection(replace(pr, state=PullState.MERGED), "f" * 40, "f" * 40, False, self.master)
        return Inspection(pr, self.master, None, self.ready and self.destination == self.master, self.destination)

    async def ancestor(self, base, tip):
        return base == tip or git(self.remote, "merge-base", base, tip) == base

    async def compare(self, base, tip, *, counts=False):
        assert counts
        distance = git(self.remote, "rev-list", "--left-right", "--count", f"{base}...{tip}")
        return await self.ancestor(base, tip), tuple(map(int, distance.split()))

    async def verified_workflow(self, head, merge=None):
        self.workflow_checks.append((head, merge))
        return "updated"

    async def preflight(self, sha):
        return {"sha": self.master, "branch": "master", "latest": "0", "current": "0",
                "config": "updated" if self.merges and self.p.alias == "api" else "original"}

    async def merge(self, live):
        assert live.ready and live.master == self.master
        assert await self.ancestor(self.master, live.pr.sha)
        self.merges.append(live.pr.sha)
        return "f" * 40

    async def parents(self, sha):
        return [self.master, self.merges[0]]

    async def dispatch(self, sha, branch):
        from harn.deployments import Run

        self.deployments.append(sha)
        return Run("1", "https://example.org/build")


async def setup(store, settings, tmp_path, monkeypatch, alias="api", conflict=True, changed=("api", "ui"), task_id=11):
    await verified(settings, store, tmp_path, changed)
    await Remotes().run(store)
    row, repo = repository(tmp_path, conflict, task_id)
    settings.allowed_user_ids = frozenset({7, 8})
    command = "test ! -e /task && test ! -e /source && test ! -e /var/run/docker.sock && test ! -e extra.tmp && grep approved report"
    with sqlite3.connect(settings.database_path) as db:
        db.execute("UPDATE tasks SET id=? WHERE id=3", (task_id,))
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            if any(c[1] == "task_id" for c in db.execute(f"PRAGMA table_info({name})")):
                db.execute(f"UPDATE {name} SET task_id=? WHERE task_id=3", (task_id,))
        for table in ("verification_projects", "verification_runs", "implementation_heads"):
            db.execute(f"UPDATE {table} SET sha=? WHERE alias=?", (row.head, alias))
        db.execute(
            "UPDATE verification_projects SET verification_command=?,verification_image='python:3.12-slim'",
            (command,),
        )
        db.execute("UPDATE publications SET source=?,target='master'", (f"ai/task-{task_id}",))
        db.execute(
            "UPDATE publications SET sha=?,remote_tip=?,pr_number=8,pr_url=substr(pr_url,1,length(pr_url)-1)||'8' WHERE alias=?",
            (row.head, row.head, alias),
        )
        db.execute("UPDATE publication_events SET next_attempt_at=NULL")
        db.execute("DELETE FROM release_progress WHERE task_id=?", (task_id,))
        db.execute("UPDATE draft_events SET next_attempt_at=NULL")
        db.execute("UPDATE processed_updates SET next_attempt_at=NULL")
        db.execute("UPDATE preparation_events SET next_attempt_at=NULL")
    async with store.engine.connect() as conn:
        p = next(p for p in await release_runs.published(conn, task_id) if p.alias == alias)
    host = Host(p, repo.remote, row.master)
    host.p = p
    monkeypatch.setattr(Repository, "remote", property(lambda self: repo.remote))
    monkeypatch.setattr(task_releases, "load_catalog", lambda *args, **kwargs: {alias: {"url": p.repository}})
    monkeypatch.setattr(task_releases, "provider_for", lambda *args: host)
    monkeypatch.setattr(task_releases, "Deployments", lambda *args: host)
    monkeypatch.setattr(task_releases, "merge_token", lambda *args: "token")
    host.pushes = []
    push = rebases.push_verified

    def record(*args, **kwargs):
        host.pushes.append((args[2], kwargs["lease"]))
        return push(*args, **kwargs)

    monkeypatch.setattr(rebases, "push_verified", record)
    return host


async def begin(store, settings, host, mode="b", update=8000, *, legacy=False):
    msg = replace(actor, update_id=update)
    await task_releases.callback(settings, store, msg, mode, str(host.p.selection))
    with sqlite3.connect(settings.database_path) as db:
        text, buttons = db.execute(
            "SELECT reply,markup FROM processed_updates WHERE update_id=?", (update,)
        ).fetchone()
        button = json.loads(buttons)["inline_keyboard"][0][0]
    token = button["callback_data"].split(":")[-1]
    action = button["callback_data"].split(":")[1]
    if legacy and action == "v":
        action = "z"
    if mode == "b":
        assert "Use Release when ready to merge and deploy." in text
        assert button["text"] in {"Confirm rebase", "Resolve conflicts", "Cancel"}
        assert f"Current master: {host.master[:7]}\n" in text
        if host.destination != host.master:
            assert f"Old dest: {host.destination[:7]}\n" in text
        else:
            assert "Old dest" not in text
        if "No rebase needed" in text:
            ahead = git(host.remote, "rev-list", "--count", f"{host.master}..{host.pr.source}")
            assert f"0 behind / {ahead} ahead" in text
    elif host.destination != host.master:
        assert f"Current master: {host.master[:7]}\n" in text
        assert f"PR reports an older destination: {host.destination[:7]}\n" in text
    assert "unavailable" in await task_releases.callback(settings, store, replace(actor, user_id=8), action, token)
    if action == "x":
        assert "No rebase needed" in text
        assert "cancelled" in await task_releases.callback(settings, store, actor, action, token)
        return None
    assert "requested" in await task_releases.callback(settings, store, actor, action, token)
    assert "unavailable" in await task_releases.callback(settings, store, actor, action, token)
    return token


async def status(store, token):
    async with store.engine.connect() as conn:
        return (await conn.exec_driver_sql("SELECT * FROM rebases WHERE token=?", (token,))).one()


async def verify(store, code=0):
    queue = VerificationQueue(store.engine)
    check = await queue.next_run(int(time()), 600)
    assert check.rebase and check.image == "python:3.12-slim"
    await queue.launched(check)
    running = await queue.next_run(int(time()), 600)
    await queue.finish(running, Result(code, "sanitized"))
    await queue.finish(running, Result(1, "late failure"))
    await queue.cleaned(running)
    return check


async def turn(store, settings, result):
    now = int(time())
    run = await rebase_agent.next_turn(store.engine, now, 600)
    runtime = Mock()
    runtime.observe.return_value = RunEvent("missing")
    await rebase_agent.process(store.engine, runtime, run)
    resumed = await rebase_agent.next_turn(store.engine, now, 600)
    assert resumed.state == "launched" and resumed.run_id == run.run_id
    assert "model-proxy" in str(codex_command(run))
    mounts = rebase_agent.mounts(settings, run)
    assert [m["Target"] for m in mounts if not m["ReadOnly"]] == ["/task/.codex"]
    output = b"\n".join(
        json.dumps(e).encode()
        for e in [
            {"type": "thread.started", "thread_id": run.resume_thread or str(uuid4())},
            {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(result)}},
            {"type": "turn.completed"},
        ]
    )
    runtime.observe.return_value = RunEvent("finished", output)
    await rebase_agent.process(store.engine, runtime, resumed)
    await rebase_agent.process(store.engine, runtime, await rebase_agent.next_turn(store.engine, now, 600))
    assert runtime.create.call_count == runtime.start.call_count == 1
    return run


resolution = {"summary": "Keep both changes", "files": {"report": "approved and new master\n"}}
question = {
    "question": "How should reports combine?",
    "options": ["Both", "Merged"],
    "recommendation": "Both for clarity",
}


@pytest.mark.parametrize("alias", ["api", "ui"])
@pytest.mark.parametrize("mode,conflict", [("b", False), ("s", False), ("b", True), ("s", True)])
async def test_task_11_update(store, settings, tmp_path, monkeypatch, open_store, alias, mode, conflict):
    host = await setup(store, settings, tmp_path, monkeypatch, alias, conflict)
    host.ready = not conflict
    host.destination = git(host.remote, "rev-parse", "master^")
    key = await begin(store, settings, host, mode)
    await rebases.poll(settings, store)
    if conflict:
        assert (await status(store, key)).phase == "RESOLVING"
        await turn(store, settings, resolution)
        await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "VERIFYING"
    check = await verify(store)
    assert not host.pushes
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "PUSHING"
    store = await open_store()
    await rebases.poll(settings, store)
    host.ready = False
    await rebases.poll(settings, store)
    assert not host.merges
    host.ready = True
    await rebases.poll(settings, store)
    assert not host.merges
    if mode == "s":
        assert (await status(store, key)).phase == "UPDATED"
    host.destination = host.master
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "DONE"
    assert host.pushes == [(check.sha + ":refs/heads/ai/task-11", (11, host.p.sha))]
    assert git(host.remote, "rev-parse", "ai/task-11") == check.sha
    assert git(host.remote, "rev-parse", "master") == host.master
    assert "approved" in git(host.remote, "show", "ai/task-11:report")
    async with store.engine.connect() as conn:
        p = next(p for p in await release_runs.published(conn, 11) if p.alias == alias)
        assert p.sha == check.sha and p.original == host.p.sha and p.pr_number == 8
    if mode == "b":
        assert await begin(store, settings, host, "b", 8001) is None
        await rebases.poll(settings, store)
        assert not await VerificationQueue(store.engine).next_run(int(time()), 600)
    if mode == "b":
        await task_releases.check_releases(settings, store)
        assert not host.merges and not host.deployments
        await begin(store, settings, host, "s", 8002)
    await task_releases.check_releases(settings, await open_store())
    assert host.merges == [check.sha] and host.deployments == ["f" * 40] and len(host.pushes) == 1


async def test_automatic_clean_replay_verifies_and_recovers_before_release(store, settings, tmp_path, monkeypatch, open_store):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False)
    ancestor = host.ancestor

    async def includes(base, tip):
        return base in (host.master, tip) if tip == "f" * 40 else await ancestor(base, tip)

    monkeypatch.setattr(host, "ancestor", includes)
    await store.toggle_auto(replace(actor, update_id=8000), settings)
    await task_releases.check_automation(settings, store)
    with sqlite3.connect(settings.database_path) as db:
        key, = db.execute("SELECT token FROM release_previews WHERE automation_id IS NOT NULL").fetchone()
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "VERIFYING"
    assert not host.pushes and not host.merges
    check = await verify(store)
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "PUSHING"
    await store.engine.dispose()
    store = await open_store()
    await rebases.poll(settings, store)
    await rebases.poll(settings, store)
    await task_releases.check_releases(settings, store)
    assert (await status(store, key)).phase == "DONE"
    assert host.pushes == [(check.sha + ":refs/heads/ai/task-11", (11, host.p.sha))]
    assert host.merges == [check.sha] and host.deployments == ["f" * 40]
    assert host.workflow_checks[-1] == (check.sha, "f" * 40)


@pytest.mark.parametrize("mode", ["manual-patch", "manual-conflict", "automatic-minor", "already-bumped", "stale-policy"])
async def test_versioned_update_verifies_before_merge(store, settings, tmp_path, monkeypatch, bot, mode, open_store):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=mode == "manual-conflict")
    backend = release_versioning.HarnPolicy()
    monkeypatch.setitem(release_versioning.DEFAULTS, host.repo, "fixture-v1")
    monkeypatch.setitem(release_versioning.POLICIES, host.repo, {"fixture-v1": backend})
    source = tmp_path / "source"
    metadata(source)
    git(source, "add", "pyproject.toml", "uv.lock")
    git(source, "commit", "-m", "Record baseline version")
    git(source, "push", host.remote, "master")
    host.master = host.destination = git(source, "rev-parse", "master")
    git(source, "switch", host.pr.source)
    if mode != "manual-conflict":
        git(source, "rebase", "master")
    if mode == "already-bumped":
        metadata(source, "0.3.8")
        git(source, "commit", "-am", "Prepare release 0.3.8")
    git(source, "push", "--force", host.remote, host.pr.source)
    head = git(source, "rev-parse", "HEAD")
    host.ready = False
    with sqlite3.connect(settings.database_path) as db:
        for table in ("verification_projects", "verification_runs", "implementation_heads"):
            db.execute(f"UPDATE {table} SET sha=? WHERE alias=?", (head, host.p.alias))
        db.execute("UPDATE publications SET sha=?,remote_tip=? WHERE alias=?", (head, head, host.p.alias))
        summary = "feat: Export reports" if mode == "automatic-minor" else "fix: Correct reports"
        db.execute("UPDATE draft_runs SET result=? WHERE run_id=?", (json.dumps({"changes": summary}), host.p.implementation))
    expected = "0.4.0" if mode == "automatic-minor" else "0.3.8"
    if mode == "automatic-minor":
        await store.toggle_auto(replace(actor, update_id=8000), settings)
        await task_releases.check_automation(settings, store)
        with sqlite3.connect(settings.database_path) as db:
            key, = db.execute("SELECT token FROM release_previews WHERE automation_id IS NOT NULL AND alias=?",
                              (host.p.alias,)).fetchone()
        await rebases.poll(settings, store)
        assert (await status(store, key)).phase == "PREPARING"
        bot.send_message.return_value = event(801, thread_id=TOPIC).message
        while await deliver_one(bot, store):
            pass
        assert any(f"Release version: {expected} · Expected tag: v{expected}" in call.kwargs["text"]
                   for call in bot.send_message.await_args_list)
    else:
        key = await begin(store, settings, host, "s")
        with sqlite3.connect(settings.database_path) as db:
            text, = db.execute("SELECT reply FROM processed_updates WHERE update_id=8000").fetchone()
        assert f"Release version: {expected} · Expected tag: v{expected}" in text
    await rebases.poll(settings, store)
    if mode == "manual-conflict":
        assert (await status(store, key)).phase == "RESOLVING"
        await turn(store, settings, resolution)
        await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "VERIFYING"
    check = await verify(store)
    assert not host.pushes and not host.merges
    if mode == "stale-policy":
        monkeypatch.setitem(release_versioning.DEFAULTS, host.repo, "fixture-v2")
        monkeypatch.setitem(release_versioning.POLICIES[host.repo], "fixture-v2", backend)
        await rebases.poll(settings, store)
        assert (await status(store, key)).phase == "FAILED"
        assert not host.pushes and not host.merges
        return
    await rebases.poll(settings, store)
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "UPDATED"
    assert host.pushes == ([] if mode == "already-bumped" else [(check.sha + ":" + f"refs/heads/{host.pr.source}", (11, head))])
    assert (check.sha == head) == (mode == "already-bumped")
    assert backend.metadata(host.remote, check.sha)[0] == expected
    await rebases.poll(settings, store)
    await task_releases.check_releases(settings, store)
    assert not host.merges
    host.ready = True
    await rebases.poll(settings, store)
    await task_releases.check_releases(settings, store)
    assert host.merges == [check.sha] and not host.deployments
    assert host.workflow_checks[-1] == (check.sha, None)
    if mode == "manual-patch":
        await store.engine.dispose()
        store = await open_store()
        monkeypatch.setattr(release_versioning, "tag_target", lambda repo, tag, settings: "f" * 40)
        await task_releases.check_releases(settings, store)
        assert host.workflow_checks[-1] == (check.sha, "f" * 40)
        assert host.merges == [check.sha] and host.deployments == ["f" * 40]


@pytest.mark.parametrize("alias", ["api", "ui"])
async def test_questions(store, settings, tmp_path, monkeypatch, open_store, bot, alias):
    host = await setup(store, settings, tmp_path, monkeypatch, alias)
    key = await begin(store, settings, host, "s")
    await rebases.poll(settings, store)
    initial = await turn(store, settings, question)
    settings.draft_models = (settings.draft_model, "replacement")
    await store.select_model(4001, -42, "replacement")
    for i in range(2):
        assert not await rebase_agent.next_turn(store.engine, int(time()), 600)
        store = await open_store()
        prompt = event(801 + i, thread_id=TOPIC).message
        bot.send_message.return_value = prompt
        while await deliver_one(bot, store):
            pass
        text = bot.send_message.await_args.kwargs["text"]
        assert "Recommendation" in text and ": <text>" in text and alias in text
        n = 9000 + i * 10
        await handle_update(
            event(n, "invalid", user_id=10, thread_id=TOPIC, reply_to_message=prompt), settings, store
        )
        await handle_update(
            event(n + 1, "stale", thread_id=TOPIC, reply_to_message=event(800 + i).message), settings, store
        )
        await handle_update(event(n + 2, "/details", thread_id=TOPIC), settings, store)
        assert (await status(store, key)).phase == "WAITING"
        with sqlite3.connect(settings.database_path) as db:
            assert (
                "Answer the rebase question"
                in db.execute("SELECT reply FROM processed_updates WHERE update_id=?", (n + 2,)).fetchone()[0]
            )
        assert await rebases.cancel(store, replace(actor, user_id=8), key) == task_releases.STALE
        answers = [event(n + j, f"both {j}", user_id=8, thread_id=TOPIC, reply_to_message=prompt) for j in (3, 4)]
        await asyncio.gather(*(handle_update(update, settings, store) for update in answers))
        assert (await status(store, key)).phase == "ANSWERED"
        store = await open_store()
        await rebases.poll(settings, store)
        run = await turn(store, settings, question if i == 0 else resolution)
        assert run.resume_thread and run.model == initial.model and run.input.count('"answer":') == i + 1
    await rebases.poll(settings, store)
    check = await verify(store)
    for _ in range(3):
        await rebases.poll(settings, store)
    assert len(host.pushes) == 1 and not host.merges and not host.deployments
    assert (await status(store, key)).confirmed
    await task_releases.check_releases(settings, await open_store())
    assert host.merges == [check.sha] and host.deployments == ["f" * 40]
    with sqlite3.connect(settings.database_path) as db:
        assert db.execute("SELECT count(*) FROM rebase_turns WHERE actor=8").fetchone()[0] == 2


async def test_cancel(store, settings, tmp_path, monkeypatch):
    host = await setup(store, settings, tmp_path, monkeypatch)
    key = await begin(store, settings, host)
    await rebases.poll(settings, store)
    await turn(store, settings, question)
    await rebases.cancel(store, actor, key)
    assert (await status(store, key)).phase == "CANCELLED"
    await rebases.poll(settings, store)
    assert not host.pushes and not (settings.workspace_root / ".rebases" / key).exists()


@pytest.mark.parametrize("alias", ["api", "ui"])
async def test_failed_checks_retry(store, settings, tmp_path, monkeypatch, alias):
    host = await setup(store, settings, tmp_path, monkeypatch, alias, False)
    key = await begin(store, settings, host, "s")
    await rebases.poll(settings, store)
    failed = await verify(store, 1)
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "FAILED"
    assert not host.pushes and not host.merges and not host.deployments
    with sqlite3.connect(settings.database_path) as db:
        report, = db.execute("SELECT reply FROM release_events WHERE event_key LIKE '%:FAILED'").fetchone()
    assert "Stage: Running saved tests" in report and "exit 1" in report
    assert "No merge or deployment" in report and "sanitized" not in report
    key = await begin(store, settings, host, "b", 8001)
    await rebases.poll(settings, store)
    assert (await verify(store)).run_id != failed.run_id
    for _ in range(3):
        await rebases.poll(settings, store)
    assert (await status(store, key)).confirmed and len(host.pushes) == 1


@pytest.mark.parametrize(
    "failure", ["digest", "settings", "worker", "missing", "master", "branch", "before", "lost", "during"]
)
async def test_stop_or_reconcile(store, settings, tmp_path, monkeypatch, open_store, failure):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=failure == "worker")
    key = await begin(store, settings, host, "s")
    if failure in ("digest", "settings"):
        with sqlite3.connect(settings.database_path) as db:
            db.execute(
                "UPDATE draft_revisions SET archive=x'00'"
                if failure == "digest"
                else "UPDATE verification_projects SET verification_command=''"
            )
        await rebases.poll(settings, store)
    else:
        await rebases.poll(settings, store)
        if failure == "worker":
            await turn(store, settings, {"files": {"other": "oops"}, "summary": "unsafe"})
        elif failure == "missing":
            queue = VerificationQueue(store.engine)
            check = await queue.next_run(int(time()), 600)
            await queue.launched(check)
            running = await queue.next_run(int(time()), 600)
            await queue.finish(running, Result(None, "", "Container missing."))
            await queue.cleaned(running)
        else:
            await verify(store)
            if failure == "master":
                host.master = git(host.remote, "rev-parse", "master^")
            if failure == "branch":
                git(host.remote, "update-ref", "refs/heads/ai/task-11", host.master)
            if failure in ("before", "lost", "during"):
                push = rebases.push_verified

                def interrupt(*args, **kwargs):
                    if failure != "before":
                        push(*args, **kwargs)
                    if failure == "during":
                        host.master = git(host.remote, "rev-parse", "master^")
                    raise WorkspaceError("Lost response")

                monkeypatch.setattr(rebases, "push_verified", interrupt)
        await rebases.poll(settings, store)
    store = await open_store()
    if failure == "lost":
        host.reported = host.p.sha
        await rebases.poll(settings, store)
        assert (await status(store, key)).phase == "UNKNOWN"
        host.reported = None
    for _ in range(3):
        await rebases.poll(settings, store)
    row = await status(store, key)
    if failure == "before":
        assert row.phase == "UNKNOWN"
        with sqlite3.connect(settings.database_path) as db:
            report, = db.execute("SELECT reply FROM release_events WHERE event_key LIKE '%:UNKNOWN'").fetchone()
        assert "Release · PR #8 · Stage: Checking push outcome" in report and row.candidate in report
        assert "No automatic retry" in report and "Lost response" not in report and "/details" not in report
        with pytest.raises(Blocked):
            await begin(store, settings, host, "b", 8001)
    elif failure == "lost":
        assert row.confirmed and row.phase == "DONE"
    else:
        assert row.phase == "FAILED"
    assert len(host.pushes) == int(failure in ("lost", "during"))
    assert not host.merges and not host.deployments


@pytest.mark.skipif(os.getenv("HARN_TEST_DOCKER") != "1", reason="requires Docker and worker image")
@pytest.mark.parametrize("external", [True, False])
async def test_docker_check(store, settings, tmp_path, monkeypatch, open_store, external):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False)
    if external:
        external_push(tmp_path, host)
    key = await begin(store, settings, host)
    await rebases.poll(settings, store)
    (settings.workspace_root / ".rebases" / key / "checkout" / "extra.tmp").touch()
    client = docker.from_env()
    runtime = VerificationRuntime(client, settings)
    try:
        queue = VerificationQueue(store.engine)
        for _ in range(100):
            check = await queue.next_run(int(time()), 600)
            if not check:
                break
            assert check.rebase == key
            await reconcile(queue, runtime, check)
            if check.state == "launched":
                queue = VerificationQueue((await open_store()).engine)
            await asyncio.sleep(0.1)
        assert (await status(store, key)).phase == "VERIFIED"
        assert not host.pushes
    finally:
        if check:
            runtime.cleanup(check)
        client.close()


async def test_independent_questions(store, settings, tmp_path, monkeypatch, bot):
    host = await setup(store, settings, tmp_path, monkeypatch)
    first = await begin(store, settings, host)
    await rebases.poll(settings, store)
    await turn(store, settings, question)
    async with store.engine.connect() as conn:
        api, ui = await release_runs.published(conn, 11)
        assert api.rebase.phase == "WAITING" and ui.rebase is None
    token = await release_runs.preview(
        store, actor, ui, 0, {"action": "rebase", "master": host.master, "head": ui.sha}
    )
    assert await release_runs.consume(store, actor, token, True)
    row = await status(store, first)
    async with store.engine.begin() as conn:
        second = (await conn.exec_driver_sql("SELECT * FROM rebases WHERE token=?", (token,))).one()
        await rebase_agent.enqueue(conn, second, row.context, settings)
    run = await rebase_agent.next_turn(store.engine, int(time()), 600)
    await rebase_agent.finish(store.engine, run, str(uuid4()), question)
    assert run.token == token
    prompts = {}
    while reply := await store.next_reply(int(time())):
        prompt_id = 1200 + len(prompts)
        if reply.source == "release":
            prompts[reply.text.splitlines()[0].split()[-1]] = prompt_id
        await store.finish_delivery(reply, prompt_id, int(time()))
    await handle_update(event(10199, "Which should I answer?", user_id=8, thread_id=TOPIC), settings, store)
    assert (await status(store, first)).phase == "WAITING"
    assert (await status(store, token)).phase == "WAITING"
    assert run.run_id[:12] in (await store.next_reply(int(time()))).text
    await handle_update(
        event(10200, f"answer {run.run_id[:12]}: Resolve UI", user_id=8, thread_id=TOPIC),
        settings,
        store,
    )
    assert (await status(store, first)).phase == "WAITING"
    assert (await status(store, token)).phase == "ANSWERED"
    await handle_update(event(10201, "Stale", user_id=8, thread_id=TOPIC,
                              reply_to_message=event(prompts["ui"]).message), settings, store)
    assert (await status(store, first)).phase == "WAITING"
    async with store.engine.connect() as conn:
        saved = (await conn.exec_driver_sql("SELECT answer,actor FROM rebase_turns WHERE run_id=?", (run.run_id,))).one()
    assert saved == ("Resolve UI", 8)


@pytest.mark.skipif(os.getenv("HARN_TEST_DOCKER") != "1", reason="requires Docker and worker image")
async def test_codex_resolution_through_proxy(store, settings, tmp_path, monkeypatch, open_store):
    from contextlib import ExitStack
    from pathlib import Path

    from harn.drafting import DockerTurn, RuntimeRunner

    host = await setup(store, settings, tmp_path, monkeypatch)
    key = await begin(store, settings, host, "s")
    await rebases.poll(settings, store)
    with ExitStack() as stack:
        client = docker.from_env()
        stack.callback(client.close)
        network = client.networks.create("harn-conflict-" + uuid4().hex, internal=True)
        stack.callback(network.remove)
        settings.worker_network = network.name
        image = os.getenv("HARN_TEST_PROXY_IMAGE", "harn-orchestrator:test")
        for alias, cmd, env in (
            (
                "upstream",
                ["python", "-c", Path(__file__).with_name("draft_upstream.py").read_text()],
                {"DRAFT_MODELS": json.dumps(settings.available_models)},
            ),
            (
                "model-proxy",
                ["python", "-m", "harn.model_proxy"],
                {
                    "OPENAI_API_KEY": "upstream-test-key",
                    "MODEL_RESPONSES_URL": "http://upstream:8080/v1/responses",
                },
            ),
        ):
            srv = client.containers.create(
                image,
                cmd,
                environment=env,
                network=network.name,
                use_config_proxy=False,
                networking_config={network.name: client.api.create_endpoint_config(aliases=[alias])},
            )
            stack.callback(srv.remove, force=True)
            srv.start()
        rootless = "name=rootless" in (client.info().get("SecurityOptions") or [])
        runner = RuntimeRunner(client, settings, user="0:0" if rootless else None)
        run = await rebase_agent.next_turn(store.engine, int(time()), 120)
        await rebase_agent.process(store.engine, DockerTurn(runner), run)
        container = runner.find(run)

        def remove():
            if worker := runner.find(run):
                worker.remove(force=True, v=True)

        stack.callback(remove)
        assert {m["Destination"]: m["RW"] for m in container.attrs["Mounts"] if m["Type"] == "bind"} == {
            "/task/.codex": True,
            "/task/inputs": False,
            "/task/checkout": False,
        }
        assert "OPENAI_API_KEY" not in str(container.attrs["Config"]["Env"])
        assert container.wait(timeout=120)["StatusCode"] == 0
        store = await open_store()
        for _ in range(2):
            recovered = await rebase_agent.next_turn(store.engine, int(time()), 120)
            assert run.run_id == recovered.run_id
            await rebase_agent.process(store.engine, DockerTurn(runner), recovered)
        assert (await status(store, key)).phase == "RESOLVED"
        await rebases.poll(settings, store)
        assert (await status(store, key)).phase == "VERIFYING"
        assert not host.pushes


async def test_review_new_head_and_retry_delivery(store, settings, tmp_path, monkeypatch, open_store, bot):
    from aiogram.exceptions import TelegramNetworkError
    from aiogram.methods import SendMessage

    from tests.fixtures import release_event

    host = await setup(store, settings, tmp_path, monkeypatch)
    with sqlite3.connect(settings.database_path) as db:
        keyboard = json.loads(db.execute("SELECT markup FROM publication_events").fetchone()[0])
        assert [[b["text"] for b in row] for row in keyboard["inline_keyboard"]] == [
            ["🚀 Release api"],
            ["🚀 Release ui"],
        ]
    await handle_update(event(1900, "/details", thread_id=TOPIC), settings, store)
    await deliver_one(bot, store, settings)
    details = bot.send_message.await_args.kwargs
    assert f"Verified commit: {host.p.sha[:7]}\n" in details["text"]
    rebase = details["reply_markup"].inline_keyboard[0][0]
    await handle_update(release_event(1901, rebase.callback_data, details["reply_markup"].inline_keyboard), settings, store, bot)
    bot.send_message.return_value = event(801).message
    await deliver_one(bot, store)
    confirm, cancel = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0]
    await handle_update(release_event(1902, confirm.callback_data, [[confirm, cancel]], message_id=801, topic=TOPIC + 1), settings, store, bot)
    await handle_update(release_event(1903, cancel.callback_data, [[confirm, cancel]], message_id=801), settings, store, bot)
    await handle_update(release_event(1904, confirm.callback_data, [[confirm, cancel]], message_id=801), settings, store, bot)
    assert not await release_runs.pending(store, actor, confirm.callback_data[6:])
    while await deliver_one(bot, store):
        pass
    key = await begin(store, settings, host, "s", legacy=True)
    bot.send_message.return_value = event(803).message
    await deliver_one(bot, store)
    await rebases.poll(settings, store)
    await turn(store, settings, resolution)
    await rebases.poll(settings, store)
    checked = await verify(store)
    tags = AsyncMock(return_value={checked.sha: "v2.0.0"})
    monkeypatch.setattr("harn.git_providers.GitHub.version_tags", tags)
    for _ in range(3):
        await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "DONE" and not host.merges
    bot.send_message.side_effect = TelegramNetworkError(SendMessage(chat_id=-42, text=""), "offline")
    await deliver_one(bot, store)
    store = await open_store()
    bot.send_message.side_effect = None
    with sqlite3.connect(settings.database_path) as db:
        db.execute("UPDATE release_events SET next_attempt_at=0")
    bot.send_message.return_value = event(802).message
    await deliver_one(bot, store)
    notice = bot.send_message.await_args.kwargs
    report, preview = notice["text"].split("\n\nConfirm release\n\n")
    assert checked.sha[:7] in report and checked.sha not in report and "Keep both" in report
    assert f"Verified commit: v2.0.0 ({checked.sha[:7]})\n" in preview
    assert f"Current master: {host.master[:7]}\nCurrent staging: {host.master[:7]}\n" in preview
    confirm, cancel = notice["reply_markup"].inline_keyboard[0]
    await handle_update(release_event(2001, confirm.callback_data, [[confirm, cancel]], message_id=802), settings, store, bot)
    await handle_update(release_event(2001, confirm.callback_data, [[confirm, cancel]], message_id=802), settings, store, bot)
    await task_releases.check_releases(settings, store)
    assert host.merges == [checked.sha] and len(host.pushes) == 1


async def test_failed_release_labels_verified_head_after_rebase(store, settings, tmp_path, monkeypatch):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False)
    token = await begin(store, settings, host, "s")
    await rebases.poll(settings, store)
    checked = await verify(store)
    for _ in range(3):
        await rebases.poll(settings, store)
    assert (await status(store, token)).phase == "DONE"
    tags = AsyncMock(return_value={host.p.sha: "v1.0.0", checked.sha: "v1.1.0"})
    monkeypatch.setattr("harn.git_providers.GitHub.version_tags", tags)
    settings.allowed_user_ids = frozenset()
    await task_releases.check_releases(settings, store)
    with sqlite3.connect(settings.database_path) as db:
        report, = db.execute("SELECT reply FROM release_events WHERE reply LIKE '%Release failed%'").fetchone()
    assert f"Commit: v1.1.0 ({checked.sha[:7]})" in report and "v1.0.0" not in report
    assert "Branch updated" in report and not host.merges and not host.deployments


@pytest.mark.parametrize("change", ["authorization", "staging", "checks", "destination"])
async def test_handoff_changes(store, settings, tmp_path, monkeypatch, change):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False)
    key = await begin(store, settings, host, "s")
    await rebases.poll(settings, store)
    await verify(store)
    for _ in range(2):
        await rebases.poll(settings, store)
    if change == "authorization":
        settings.allowed_user_ids = frozenset({8})
    elif change == "staging":

        async def changed(_):
            return {"sha": host.master, "branch": "master", "latest": "9"}

        host.preflight = changed
    else:
        if change == "destination":
            host.destination = git(host.remote, "rev-parse", "master^")
        else:
            host.ready = False
        with sqlite3.connect(settings.database_path) as db:
            db.execute("UPDATE rebases SET updated=0")
    await rebases.poll(settings, store)
    row = await status(store, key)
    assert row.confirmed and row.phase == "FAILED"
    with sqlite3.connect(settings.database_path) as db:
        report, = db.execute("SELECT reply FROM release_events WHERE event_key LIKE '%:FAILED'").fetchone()
    assert "Checking merge readiness" in report and "Branch updated" in report and row.candidate in report
    assert "No merge or deployment" in report and "/details" in report
    assert not host.merges and not host.deployments and len(host.pushes) == 1


@pytest.mark.parametrize("mode", ["s", "b"])
async def test_destination_refresh_and_rejection(store, settings, tmp_path, monkeypatch, mode, open_store):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False)
    old = git(host.remote, "rev-parse", "master^")
    for host.destination in (host.p.sha, git(host.remote, "commit-tree", "master^{tree}", "-p", "master", "-m", "ahead")):
        with pytest.raises(Blocked, match="not an ancestor"):
            await task_releases.proposal(settings, host.p, standalone=mode == "b")
    host.destination = old
    await task_releases.callback(settings, store, replace(actor, update_id=8000), mode, str(host.p.selection))
    with sqlite3.connect(settings.database_path) as db:
        token, = db.execute("SELECT token FROM release_previews").fetchone()
    host.destination = host.master
    store = await open_store()
    assert "requested" in await task_releases.callback(settings, store, actor, "c", token)
    await rebases.poll(settings, store)
    assert (await status(store, token)).master == host.master
    await verify(store)
    git(host.remote, "update-ref", "refs/heads/master", old)
    host.master = old
    await rebases.poll(settings, store)
    assert (await status(store, token)).phase == "FAILED"
    assert not host.pushes and not host.merges and not host.deployments


def external_push(tmp_path, host, *, current=True):
    source = tmp_path / "source"
    git(source, "switch", "--detach", host.master if current else host.p.sha)
    (source / "report").write_text("new master + approved\n" if current else "approved\n")
    (source / "manual").write_text("manual fix\n")
    git(source, "add", "report", "manual")
    git(source, "commit", "-m", "Manual fix")
    ref = "refs/heads/" + host.p.source
    git(source, "push", "--force-with-lease=" + ref + ":" + host.p.sha, host.remote, "HEAD:" + ref)
    return git(source, "rev-parse", "HEAD")


def replace_pr(host, number):
    host.pr = replace(host.pr, number=number, url=host.p.pr_url.rsplit("/", 1)[0] + f"/{number}")


@pytest.mark.parametrize("mode", ["b", "s"])
@pytest.mark.parametrize("current", [True, False])
@pytest.mark.parametrize("alias", ["api", "ui"])
async def test_external_update(store, settings, tmp_path, monkeypatch, open_store, mode, current, alias):
    host = await setup(store, settings, tmp_path, monkeypatch, alias, conflict=False)
    source = external_push(tmp_path, host, current=current)
    replace_pr(host, 9)
    host.ready = False
    token = await begin(store, settings, host, mode)
    await rebases.poll(settings, store)
    row = await status(store, token)
    assert row.head == host.p.sha and row.phase == "VERIFYING"
    path = settings.workspace_root / ".rebases" / token / "checkout"
    assert git(path, "rev-parse", "HEAD") == row.candidate
    assert (path / "manual").read_text() == "manual fix\n"
    assert (row.candidate == source) == current
    check = await verify(store)
    store = await open_store()
    await rebases.poll(settings, store)
    if not current:
        assert (await status(store, token)).phase == "PUSHING"
        await rebases.poll(settings, store)
    assert (await status(store, token)).phase == "UPDATED"
    assert host.pushes == ([] if current else [(check.sha + ":refs/heads/ai/task-11", (11, source))])
    await rebases.poll(settings, store)
    assert not host.merges and not host.deployments
    host.ready = True
    store = await open_store()
    await rebases.poll(settings, store)
    assert (await status(store, token)).phase == "DONE"
    async with store.engine.connect() as conn:
        p = next(p for p in await release_runs.published(conn, 11) if p.alias == alias)
        assert not p.broken and p.sha == check.sha and p.original == host.p.sha
        assert (p.pr_number, p.pr_url) == (9, host.pr.url)
        original = (await conn.exec_driver_sql("SELECT sha,pr_number FROM publications WHERE alias=?", (alias,))).one()
        assert original == (host.p.sha, 8)
    if mode == "b":
        assert not await release_runs.active(store, -42)
        await begin(store, settings, host, "s", 8001)
    host.evidence = AsyncMock(return_value=("RELEASED", "1"))
    await task_releases.check_releases(settings, store)
    await task_releases.check_releases(settings, store)
    assert host.merges == [check.sha] and host.deployments == ["f" * 40]
    async with store.engine.connect() as conn:
        binding = json.loads((await conn.exec_driver_sql(
            "SELECT binding FROM finalization_steps WHERE step=?", ("branch:" + alias,)
        )).scalar_one())
        assert (binding["pr_number"], binding["pr_url"], binding["sha"]) == (9, host.pr.url, check.sha)
        assert not binding["broken"]


@pytest.mark.parametrize("cause", ["failure", "changed", "master", "replacement", "closed", "empty", "command"])
async def test_external_recheck_required(store, settings, tmp_path, monkeypatch, cause):
    host = await setup(store, settings, tmp_path, monkeypatch)
    external_push(tmp_path, host)
    if cause == "empty":
        empty = git(host.remote, "commit-tree", "master^{tree}", "-p", "master", "-m", "no diff")
        git(host.remote, "update-ref", "refs/heads/ai/task-11", empty)
    token = await begin(store, settings, host, "s")
    await rebases.poll(settings, store)
    if cause != "empty":
        await verify(store, int(cause == "failure"))
        if cause == "changed":
            git(host.remote, "update-ref", "refs/heads/ai/task-11", host.master)
        elif cause == "master":
            host.master = git(host.remote, "rev-parse", "master^")
            git(host.remote, "update-ref", "refs/heads/master", host.master)
        elif cause == "replacement":
            replace_pr(host, 9)
        elif cause == "closed":
            host.pr = replace(host.pr, state=PullState.CLOSED)
        elif cause == "command":
            with sqlite3.connect(settings.database_path) as db:
                db.execute("UPDATE verification_projects SET verification_command='another command'")
    await rebases.poll(settings, store)
    row = await status(store, token)
    assert row.phase == "FAILED" and not row.confirmed
    async with store.engine.connect() as conn:
        p = next(p for p in await release_runs.published(conn, 11) if p.alias == host.p.alias)
        assert p.sha == host.p.sha and p.pr_number == 8 and not p.broken
    assert not host.pushes and not host.merges and not await release_runs.active(store, -42)


@pytest.mark.parametrize("mode", ["b", "s"])
async def test_new_pr_same_verified_head(store, settings, tmp_path, monkeypatch, mode):
    host = await setup(store, settings, tmp_path, monkeypatch)
    source = external_push(tmp_path, host)
    await begin(store, settings, host)
    await rebases.poll(settings, store)
    await verify(store)
    for _ in range(3):
        await rebases.poll(settings, store)
    replace_pr(host, 9)
    token = await begin(store, settings, host, mode, 8001)
    for _ in range(2):
        await rebases.poll(settings, store)
    assert (await status(store, token)).confirmed
    assert not await VerificationQueue(store.engine).next_run(int(time()), 600)
    async with store.engine.connect() as conn:
        p = next(p for p in await release_runs.published(conn, 11) if p.alias == host.p.alias)
        assert not p.broken and (p.sha, p.pr_number) == (source, 9)
    await task_releases.check_releases(settings, store)
    assert not host.pushes and host.merges == ([source] if mode == "s" else [])


async def test_legacy_resolution_requires_release_consent(store, settings, tmp_path, monkeypatch, open_store):
    host = await setup(store, settings, tmp_path, monkeypatch)
    source = external_push(tmp_path, host, current=False)
    token = await begin(store, settings, host, "s", legacy=True)
    await rebases.poll(settings, store)
    assert (await status(store, token)).phase == "RESOLVING"
    await turn(store, settings, resolution)
    store = await open_store()
    await rebases.poll(settings, store)
    check = await verify(store)
    for _ in range(3):
        await rebases.poll(settings, store)
    assert host.pushes == [(check.sha + ":refs/heads/ai/task-11", (11, source))]
    assert git(host.remote, "show", "ai/task-11:manual") == "manual fix"
    assert (await status(store, token)).conflicted
    assert not await release_runs.active(store, -42)
    assert not host.merges and not host.deployments
    await begin(store, settings, host, "s", 8001)
    await task_releases.check_releases(settings, store)
    assert host.merges == [check.sha]


@pytest.mark.parametrize("mode", ["b", "s"])
async def test_decline_during_standalone_rebase_but_not_release(store, settings, tmp_path, monkeypatch, mode):
    host = await setup(store, settings, tmp_path, monkeypatch)
    key = await begin(store, settings, host, mode)
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "RESOLVING"
    await handle_update(event(9700, "/decline", thread_id=TOPIC), settings, store)
    task = await store.task(-42, TOPIC)
    if mode == "s":
        assert task.state == "IMPLEMENTED" and (await status(store, key)).phase == "RESOLVING"
    else:
        assert task.state == "DECLINED" and (await status(store, key)).phase == "CANCELLED"
        assert not await rebase_agent.next_turn(store.engine, int(time()), 600)
        await rebases.poll(settings, store)
        assert (await status(store, key)).cleaned
    assert not host.pushes and not host.merges and not host.deployments


async def test_external_push_unknown_keeps_pinned_pr(store, settings, tmp_path, monkeypatch, open_store):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False)
    source = external_push(tmp_path, host, current=False)
    replace_pr(host, 9)
    token = await begin(store, settings, host, "s")
    await rebases.poll(settings, store)
    check = await verify(store)
    await rebases.poll(settings, store)
    host.reported = source
    await rebases.poll(settings, store)
    assert (await status(store, token)).phase == "UNKNOWN"
    store = await open_store()
    host.reported = None
    await rebases.poll(settings, store)
    await rebases.poll(settings, store)
    await task_releases.check_releases(settings, store)
    assert host.pushes == [(check.sha + ":refs/heads/ai/task-11", (11, source))]
    assert host.merges == [check.sha]


async def test_release_after_failed_automatic_resolution(store, settings, tmp_path, monkeypatch, open_store):
    host = await setup(store, settings, tmp_path, monkeypatch)
    failed = await begin(store, settings, host)
    await rebases.poll(settings, store)
    await turn(store, settings, {"files": {"wrong": "incomplete"}, "summary": "Unresolved"})
    await rebases.poll(settings, store)
    assert (await status(store, failed)).phase == "FAILED"

    source = external_push(tmp_path, host)
    token = await begin(store, settings, host, "s", 8001)
    await rebases.poll(settings, store)
    assert (await verify(store)).sha == source
    await rebases.poll(settings, store)
    store = await open_store()
    await rebases.poll(settings, store)
    assert (await status(store, token)).confirmed
    await task_releases.check_releases(settings, store)
    assert not host.pushes and host.merges == [source] and host.deployments == ["f" * 40]


@pytest.mark.parametrize("mode", ["manual", "automatic", "prepared", "changed-check"])
async def test_tag_release_without_staging(store, settings, tmp_path, monkeypatch, bot, open_store, mode):
    from harn import finalization
    from tests.test_release_versioning import davo_metadata

    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False, changed=("api",))
    backend = release_versioning.DavoToolsPolicy()
    monkeypatch.setitem(release_versioning.POLICIES, host.repo, {"davo-tools-v1": backend})
    entry = {"url": host.p.repository, "release_versioning": "davo-tools-v1"}
    monkeypatch.setattr(task_releases, "load_catalog", lambda *args, **kwargs: {host.p.alias: entry})
    host.preflight = host.verified_workflow = host.dispatch = AsyncMock(side_effect=AssertionError("staging"))
    host.release_version_passed = AsyncMock(return_value=False)
    source = tmp_path / "source"
    davo_metadata(source)
    git(source, "add", ".")
    git(source, "commit", "-m", "Baseline")
    git(source, "push", host.remote, "master")
    host.master = host.destination = git(source, "rev-parse", "master")
    git(source, "switch", host.pr.source)
    if mode == "prepared":
        git(source, "rebase", "master")
        davo_metadata(source, "1.7.2")
        git(source, "commit", "-am", "Manual bump")
        git(source, "push", "--force", host.remote, host.pr.source)
    head = git(source, "rev-parse", "HEAD")
    with sqlite3.connect(settings.database_path) as db:
        for table in ("verification_projects", "verification_runs", "implementation_heads"):
            db.execute(f"UPDATE {table} SET sha=? WHERE alias=?", (head, host.p.alias))
        db.execute("UPDATE publications SET sha=?,remote_tip=? WHERE alias=?", (head, head, host.p.alias))
        db.execute("UPDATE draft_runs SET result=? WHERE run_id=?",
                   (json.dumps({"changes": "fix: Correct reports"}), host.p.implementation))
    host.ready = False
    if mode == "automatic":
        await store.toggle_auto(replace(actor, update_id=8000), settings)
        await task_releases.check_automation(settings, store)
        bot.send_message.return_value = event(801, thread_id=TOPIC).message
        while await deliver_one(bot, store):
            pass
        assert any("Version: 1.7.1 → 1.7.2" in call.kwargs["text"] for call in bot.send_message.await_args_list)
    else:
        await begin(store, settings, host, "s")
        with sqlite3.connect(settings.database_path) as db:
            text, = db.execute("SELECT reply FROM processed_updates WHERE update_id=8000").fetchone()
        assert "Version: 1.7.1 → 1.7.2\nExpected tag: v1.7.2" in text
        assert "Wait for CI" in text and "Verify release tag" in text and "staging" not in text
    await rebases.poll(settings, store)
    check = await verify(store)
    assert not host.pushes
    await rebases.poll(settings, store)
    await rebases.poll(settings, store)
    assert (check.sha == head) == (mode == "prepared")
    assert len(host.pushes) == (0 if mode == "prepared" else 1)
    assert backend.metadata(host.remote, check.sha)[0] == "1.7.2"
    host.ready = True
    await rebases.poll(settings, store)
    await task_releases.check_releases(settings, store)
    assert not host.merges and host.release_version_passed.await_count == 1
    host.release_version_passed.return_value = True
    await rebases.poll(settings, store)
    host.release_version_passed.return_value = mode != "changed-check"
    await task_releases.check_releases(settings, store)
    assert host.release_version_passed.await_count == 3
    if mode == "changed-check":
        assert not host.merges
        return
    assert host.merges == [check.sha]
    await store.engine.dispose()
    store = await open_store()
    monkeypatch.setattr(release_versioning, "tag_target", lambda repo, tag, settings: "f" * 40)
    await task_releases.check_releases(settings, store)
    async with store.engine.connect() as conn:
        project = next(p for p in await release_runs.published(conn, 11) if p.alias == host.p.alias)
        assert project.state == "RELEASED" and project.merge_sha == "f" * 40
        assert project.release_versioning["completion"] == "tag"
        text, markup = (await conn.exec_driver_sql(
            "SELECT reply,markup FROM release_events WHERE event_key LIKE '%:RELEASED:RELEASED'"
        )).one()
        assert "Version: 1.7.2\nTag: v1.7.2\nCommit: fffffff" in text and "staging" not in text
        assert "View tag" in markup and "/tree/v1.7.2" in markup and host.pr.url in markup
    assert (await store.task(-42, TOPIC)).state == "RELEASED"
    for name in ("clean_branch", "sync_specs", "clean_workspace"):
        monkeypatch.setattr(finalization, name, AsyncMock(return_value="Done"))
    for _ in range(3):
        assert await finalization.finalize_one(settings, store)
    assert (await store.task(-42, TOPIC)).state == "DONE"
    host.preflight.assert_not_awaited()
    assert host.merges == [check.sha]
