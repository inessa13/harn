import asyncio
import json
import sqlite3
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zipfile import ZipFile

import pytest
import pytest_asyncio

from harn import finalization, finalization_runs, spec_repair_agent, spec_repair_files, spec_repair_runs
from harn.finalization_specs import Archive, repair_diagnostic
from harn.git_urls import Repository
from harn.intake import IncomingMessage
from harn.interfaces import Blocked, Inspection, PullRequest, PullState, RunEvent
from harn.recording import RecordingError, RecordingRepository
from harn.storage import PendingReply
from harn.telegram import handle_update
from tests.fixtures import event, release_event
from tests.test_artifact_deletion import seed_task, workspace
from tests.test_publication import Remotes, verified
from tests.test_recording import TASK_PATH, TOPIC, commit, git, remote


pytestmark = pytest.mark.asyncio
META = "https://github.com/team/meta"
STAMP = 1797984000
BASE_SPEC = "openspec/specs/group/example/spec.md"


def requirement(name, description):
    return f"### Requirement: {name}\n\nThe system SHALL {description}.\n\n#### Scenario: Example\n- **WHEN** checked\n- **THEN** it works\n"


CANONICAL = ("# example Specification\n\n## Purpose\n\nAn example of specification synchronization.\n\n## Requirements\n\n"
             + "\n".join(requirement(name, "retain " + name) for name in ("Preserve", "Modify", "Remove", "Rename")))
DELTA = ("## ADDED Requirements\n\n" + requirement("Add", "add something")
         + "\n## MODIFIED Requirements\n\n" + requirement("Modify", "change the retained text")
         + "\n## REMOVED Requirements\n\n### Requirement: Remove\n\n**Reason**: Obsolete.\n"
         "**Migration**: Use the new requirement.\n"
         "\n## RENAMED Requirements\n\n- FROM: `### Requirement: Rename`\n- TO: `### Requirement: Renamed`\n")
FILES = {"proposal.md": b"## Why\n\nUpdate the example.\n\n## What Changes\n\n- Update example.\n",
         "design.md": b"# Design\n\nExample.\n", "tasks.md": b"## 1. Tasks\n\n- [ ] Example\n",
         "specs/group/example/spec.md": DELTA.encode()}


def seed_meta(remote):
    bare, checkout = remote(META, "develop")
    git(checkout, "checkout", "-b", "develop")
    commit(checkout, BASE_SPEC, CANONICAL.encode())
    for path, data in FILES.items():
        commit(checkout, f"{TASK_PATH}/{path}", data)
    git(checkout, "push", str(bare), "develop")
    head = git(checkout, "rev-parse", "HEAD").decode().strip()
    return bare, checkout, head


async def make_archive(root, recording):
    repo = RecordingRepository(root, 3, META, FILES)
    await repo.initialize()
    return Archive(repo, 3, STAMP, recording)


async def test_meta_sync_reconciles_lost_push_and_proves_prior_archive(remote, monkeypatch):
    bare, checkout, recording = seed_meta(remote)
    saved = AsyncMock()
    with TemporaryDirectory() as root:
        archive = await make_archive(Path(root), recording)
        push = archive.repo.push

        async def lost(*args):
            await push(*args)
            raise RecordingError("Connection interrupted after push.")

        monkeypatch.setattr(archive.repo, "push", lost)
        candidate = await archive.publish("develop", None, None, saved)
    assert saved.await_args.args == (recording, candidate)
    assert git(bare, "rev-parse", "develop").decode().strip() == candidate
    spec = git(bare, "show", f"{candidate}:{BASE_SPEC}").decode()
    assert all(name in spec for name in ("Requirement: Preserve", "Requirement: Renamed", "Requirement: Add",
                                         "change the retained text"))
    assert "Requirement: Remove\n" not in spec
    assert "Requirement: Rename\n" not in spec
    assert git(bare, "ls-tree", candidate, "--", TASK_PATH) == b""
    for path, data in FILES.items():
        assert git(bare, "show", f"{candidate}:{archive.destination}/{path}") == data
    assert git(bare, "show", f"{candidate}:keep.txt") == b"Preserve me\n"
    git(checkout, "fetch", str(bare), "develop")
    git(checkout, "merge", "--ff-only", "FETCH_HEAD")
    commit(checkout, "unrelated.txt", b"Later update\n")
    git(checkout, "push", str(bare), "develop")
    saved.reset_mock()
    with TemporaryDirectory() as root:
        archive = await make_archive(Path(root), recording)
        assert await archive.publish("develop", recording, candidate, saved) == candidate
        assert await archive.publish("develop", None, None, saved) == candidate
    saved.assert_not_awaited()


@pytest.mark.parametrize("change", ["advance", "compatible", "refuse", "collision", "incompatible"])
async def test_meta_push_does_not_discard_on_conflict(remote, monkeypatch, change):
    bare, checkout, recording = seed_meta(remote)
    saved = AsyncMock()
    with TemporaryDirectory() as root:
        archive = await make_archive(Path(root), recording)
        if change == "collision":
            commit(checkout, f"{archive.destination}/proposal.md", b"Other archive\n")
            git(checkout, "push", str(bare), "develop")
            with pytest.raises(Blocked, match="archive path"):
                await archive.publish("develop", None, None, saved)
            saved.assert_not_awaited()
        elif change == "refuse":
            hook = bare / "hooks/pre-receive"
            hook.write_text("#!/bin/sh\nexit 1\n")
            hook.chmod(0o700)
            with pytest.raises(RecordingError, match="Could not push"):
                await archive.publish("develop", None, None, saved)
            saved.assert_awaited_once()
        else:
            push = archive.repo.push

            async def advance(*args):
                if saved.await_count == 1:
                    path = BASE_SPEC if change in {"compatible", "incompatible"} else "unrelated.txt"
                    data = (CANONICAL.replace("retain Preserve", "retain independent content").encode()
                            if change == "compatible" else b"Parallel update\n")
                    commit(checkout, path, data)
                    git(checkout, "push", str(bare), "develop")
                await push(*args)

            monkeypatch.setattr(archive.repo, "push", advance)
            if change in {"advance", "compatible"}:
                candidate = await archive.publish("develop", None, None, saved)
                assert saved.await_count == 2
                if change == "compatible":
                    assert b"retain independent content" in git(bare, "show", f"{candidate}:{BASE_SPEC}")
                else:
                    assert git(bare, "show", f"{candidate}:unrelated.txt") == b"Parallel update\n"
                return
            with pytest.raises(Blocked, match="advanced"):
                await archive.publish("develop", None, None, saved)
    assert git(bare, "show", f"develop:{TASK_PATH}/proposal.md") == FILES["proposal.md"]


@pytest.mark.parametrize("operation", ["delete", "missing", "race", "lost_response"])
async def test_product_branch_cleanup_uses_atomic_lease(settings, remote, monkeypatch, operation):
    bare, checkout = remote(META, "develop")
    source = "ai/task-3"
    ref = "refs/heads/" + source
    if operation != "missing":
        git(checkout, "push", str(bare), "HEAD:" + ref)
    head = git(checkout, "rev-parse", "HEAD").decode().strip()
    merge = "a" * 40
    repository = Repository.parse(META)
    pr = PullRequest(repository, source, "master", 4, META + "/pull/4", PullState.MERGED, head, "")
    api = SimpleNamespace(inspect_pull=AsyncMock(return_value=Inspection(pr, merge, merge, False, merge)),
                          parents=AsyncMock(return_value=["b" * 40, head]), ancestor=AsyncMock(return_value=True))
    monkeypatch.setattr(finalization, "provider_for", lambda *_: api)
    project = SimpleNamespace(repository=META, source=source, target="master", publication_target="develop",
                              pr_number=4, pr_url=pr.url, sha=head, merge_sha=merge, broken=False)
    push = finalization.push_verified

    def write(*args, **kwargs):
        if operation == "race":
            commit(checkout, "advance", b"A new branch tip\n")
            git(checkout, "push", str(bare), "HEAD:" + ref)
        push(*args, **kwargs)
        if operation == "lost_response":
            raise finalization.WorkspaceError("Lost response")

    wrapped = Mock(side_effect=write)
    monkeypatch.setattr(finalization, "push_verified", wrapped)
    if operation == "race":
        with pytest.raises(Blocked, match="moved during cleanup"):
            await finalization.clean_branch(settings, 3, project)
        assert git(bare, "rev-parse", ref) == git(checkout, "rev-parse", "HEAD")
    else:
        result = await finalization.clean_branch(settings, 3, project)
        assert ("already absent" if operation == "missing" else "removed") in result
        assert git(bare, "for-each-ref", ref) == b""
        assert wrapped.call_count == (0 if operation == "missing" else 1)
    api.parents.assert_awaited_once_with(merge)


async def test_workspace_waits_for_remote_and_runtime(store, settings, db_path, workspace, monkeypatch):
    seed_task(db_path, "RELEASED")
    async with store.engine.begin() as conn:
        await finalization_runs.enqueue(conn, 3, "branch:api", "branch", {})
        await finalization_runs.enqueue(conn, 3, "spec", "spec", {})
        await finalization_runs.enqueue(conn, 3, "workspace", "workspace", {})
    clean_branch = AsyncMock(side_effect=Blocked("Ref moved."))
    sync = AsyncMock(return_value="Synced and archived.")
    runtime = AsyncMock(return_value="Runtime still active.")
    monkeypatch.setattr(finalization, "clean_branch", clean_branch)
    monkeypatch.setattr(finalization, "sync_specs", sync)
    monkeypatch.setattr(finalization, "runtime_blocker", runtime)
    assert await finalization.finalize_one(settings, store)
    assert (await store.task(-42, TOPIC)).state == "CLEANING_UP"
    assert await finalization.finalize_one(settings, store)
    assert not await finalization.finalize_one(settings, store)
    assert workspace.exists()
    runtime.assert_not_awaited()
    clean_branch.side_effect = None
    clean_branch.return_value = "Removed the merged branch."
    async with store.engine.begin() as conn:
        await finalization_runs.retry(conn, 3)
    assert await finalization.finalize_one(settings, store)
    assert await finalization.finalize_one(settings, store)
    assert workspace.exists()
    assert not await finalization.finalize_one(settings, store)
    runtime.return_value = None
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE finalization_steps SET next_at=0 WHERE kind='workspace'")
    assert await finalization.finalize_one(settings, store)
    assert not workspace.exists()
    assert not await finalization.finalize_one(settings, store)
    sync.assert_awaited_once()
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT state FROM tasks WHERE id=3").fetchone() == ("DONE",)
        assert db.execute("SELECT DISTINCT state FROM finalization_steps").fetchall() == [("done",)]


async def test_sync_uses_exact_recording_of_published_implementation(store, settings, tmp_path, remote):
    bare, _, recording = seed_meta(remote)
    await verified(settings, store, tmp_path, changed=("api",))
    buffer = BytesIO()
    with ZipFile(buffer, "w") as snapshot:
        for path, data in FILES.items():
            snapshot.writestr(path, data)
    payload = buffer.getvalue()
    digest = sha256(payload).hexdigest()
    link = META + "/commit/" + recording
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE draft_revisions SET archive=?,sha256=?", (payload, digest))
        await conn.exec_driver_sql("UPDATE draft_approvals SET sha256=?", (digest,))
        await conn.exec_driver_sql("UPDATE draft_runs SET sha256=?,spec_commit=? WHERE stage='IMPLEMENTING'",
                                   (digest, recording))
        await conn.exec_driver_sql("UPDATE verification_requests SET sha256=?,spec_commit=?", (digest, recording))
        await conn.exec_driver_sql("UPDATE spec_recordings SET commit_sha=?,commit_url=?,branch='develop'",
                                   (recording, link))
    await Remotes().run(store)
    async with store.engine.begin() as conn:
        implementation = (await conn.exec_driver_sql("SELECT implementation_id FROM publication_batches")).scalar_one()
        await finalization_runs.enqueue(conn, 3, "spec", "spec", {
            "implementation": implementation, "approval": link, "stamp": STAMP,
        })
    settings.meta_repo_branch = "default"
    assert await finalization.finalize_one(settings, store)
    async with store.engine.connect() as conn:
        state, detail = (await conn.exec_driver_sql("SELECT state,detail FROM finalization_steps")).one()
    assert state == "done"
    assert f"{META}/commit/" in detail
    assert b"Requirement: Renamed" in git(bare, "show", f"develop:{BASE_SPEC}")
    assert git(bare, "ls-tree", "default", "--", "openspec") == b""


async def test_no_change_task_does_not_finalize(store, settings, tmp_path):
    await verified(settings, store, tmp_path, changed=())
    assert (await store.task(-42, TOPIC)).state == "DONE"
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE spec_recordings SET branch='develop'")
    await handle_update(event(500, "/delete", thread_id=TOPIC), settings, store)
    async with store.engine.connect() as conn:
        assert (await conn.exec_driver_sql("SELECT count(*) FROM finalization_steps")).scalar_one() == 0
        assert (await conn.exec_driver_sql("SELECT count(*) FROM artifact_prompts")).scalar_one() == 1
    assert not await finalization.finalize_one(settings, store)


@pytest_asyncio.fixture
async def blocked_spec_repair(store, settings, db_path, workspace, remote, monkeypatch):
    bare, checkout, recording = seed_meta(remote)
    duplicate = CANONICAL + "\n" + requirement("ADD", "add something")
    commit(checkout, BASE_SPEC, duplicate.encode())
    git(checkout, "push", str(bare), "develop")
    head = git(bare, "rev-parse", "develop").decode().strip()
    monkeypatch.setattr(finalization, "runtime_blocker", AsyncMock(return_value=None))
    monkeypatch.setattr(finalization, "clean_branch", AsyncMock(side_effect=AssertionError("branch already cleaned")))
    config = SimpleNamespace(repo_url=META, branch="develop", commit_sha=recording, archive=None, sha256=None)
    monkeypatch.setattr(finalization, "recording_for", AsyncMock(return_value=config))
    monkeypatch.setattr(finalization, "approved_files", lambda *_: FILES)
    seed_task(db_path, "DONE")
    async with store.engine.begin() as conn:
        await finalization_runs.enqueue(conn, 3, "branch:api", "branch", {})
        await conn.exec_driver_sql("UPDATE finalization_steps SET state='done' WHERE kind='branch'")
        await finalization_runs.enqueue(conn, 3, "spec", "spec", {"stamp": STAMP})
        await finalization_runs.enqueue(conn, 3, "workspace", "workspace", {})
    assert await finalization.finalize_one(settings, store)
    assert not await finalization.finalize_one(settings, store)
    async with store.engine.connect() as conn:
        row = await spec_repair_runs.latest(conn, 3)
        notice = (await conn.exec_driver_sql("SELECT id,reply,markup FROM release_events")).one()
        assert (await conn.exec_driver_sql("SELECT count(*) FROM spec_repair_turns")).scalar_one() == 0
    assert row.state == "offered" and row.head == head and row.recording == recording
    assert "conflicts with a live requirement" in notice.reply and "Repair specs with Codex" in notice.markup
    await store.finish_delivery(PendingReply(notice.id, -42, TOPIC, notice.reply, "release", notice.markup), 800, 1)
    return SimpleNamespace(bare=bare, checkout=checkout, head=head, token=row.token, keyboard=json.loads(notice.markup))


async def start_repair(store, settings, job):
    start = f"specrepair:start:{job.token}"
    assert await spec_repair_runs.callback(settings, store, IncomingMessage(700, -42, TOPIC, 7, ""), 800, start) == (
        "Spec repair requested."
    )
    assert await finalization.finalize_one(settings, store)
    return await spec_repair_agent.next_turn(store.engine, int(time()), 600)


def worker_output(session, result):
    return ("\n".join(json.dumps(event) for event in (
        {"type": "thread.started", "thread_id": session},
        {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(result)}},
        {"type": "turn.completed"},
    )) + "\n").encode()


async def worker_result(store, turn, result):
    session = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    runtime = Mock()
    runtime.observe.return_value = RunEvent("finished", worker_output(session, result))
    await spec_repair_agent.process(store.engine, runtime, turn)
    cleanup = await spec_repair_agent.next_turn(store.engine, int(time()), 600)
    assert cleanup.state == "cleanup"
    await spec_repair_agent.process(store.engine, runtime, cleanup)
    runtime.cleanup.assert_called_once()
    return session


async def test_opt_in_repair_asks_and_recovers_lost_publication(store, settings, workspace, bot, blocked_spec_repair,
                                                              monkeypatch, open_store):
    job = blocked_spec_repair
    start = f"specrepair:start:{job.token}"
    for update, user, message in [(701, 42, 800), (702, 7, 801)]:
        forged = release_event(update, start, job.keyboard["inline_keyboard"], actor=user, message_id=message)
        await handle_update(forged, settings, store, bot)
        assert "unavailable" in bot.answer_callback_query.await_args.kwargs["text"]
    trigger = release_event(703, start, job.keyboard["inline_keyboard"], message_id=800)
    await handle_update(trigger, settings, store, bot)
    assert bot.answer_callback_query.await_args.kwargs["text"] == "Spec repair requested."
    await handle_update(trigger, settings, store, bot)
    assert bot.answer_callback_query.await_args.kwargs["text"] == "This repair action is unavailable."
    assert await finalization.finalize_one(settings, store)
    turn = await spec_repair_agent.next_turn(store.engine, int(time()), 600)
    mounts = spec_repair_files.mounts(settings, turn)
    assert {mount["Target"] for mount in mounts if not mount["ReadOnly"]} == {"/task/.codex", f"/task/canonical/{BASE_SPEC}"}
    question = {"question": "Is this requirement already reflected?", "options": ["It is", "It differs"],
                "recommendation": "Confirm the live text is identical."}
    session = await worker_result(store, turn, question)
    async with store.engine.begin() as conn:
        assert "active" in await finalization_runs.retry(conn, 3)
        report, _ = await spec_repair_runs.describe(conn, 3)
        assert report == "Question waiting for delivery."
        notice = (await conn.exec_driver_sql("SELECT id,reply,markup FROM release_events WHERE event_key LIKE 'spec-repair-question:%'")).one()
    assert "Reply to continue" in notice.reply
    await store.finish_delivery(PendingReply(notice.id, -42, TOPIC, notice.reply, "release", notice.markup), 810, 1)
    assert workspace.exists() and not await finalization.finalize_one(settings, store)
    store = await open_store()
    other = IncomingMessage(720, -42, TOPIC + 1, 7, "Wrong topic")
    assert not await store.route_topic_text(other, 820, 810)
    answers = await asyncio.gather(*(store.route_topic_text(IncomingMessage(update, -42, TOPIC, 7, "It is"), update, 810)
                                     for update in (721, 722)))
    assert sum(answers) == 1
    continuation = await spec_repair_agent.next_turn(store.engine, int(time()), 600)
    assert continuation.resume_thread == session and "It is" in continuation.input
    folder = spec_repair_files.workspace(settings, job.token)
    (folder / "canonical" / BASE_SPEC).write_text(CANONICAL, encoding="utf-8")
    await worker_result(store, continuation, {"summary": "Reconciled the already-present addition."})

    fetch = RecordingRepository.fetch

    async def lost_acknowledgement(self, ref):
        result = await fetch(self, ref)
        if result != job.head:
            raise RecordingError("Lost acknowledgement while fetching the published result.")
        return result

    with monkeypatch.context() as transient:
        transient.setattr(RecordingRepository, "fetch", lost_acknowledgement)
        assert await finalization.finalize_one(settings, store)
    candidate = git(job.bare, "rev-parse", "develop").decode().strip()
    assert candidate != job.head and workspace.exists()
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE finalization_steps SET next_at=0 WHERE step='spec'")
    assert await finalization.finalize_one(settings, await open_store())
    assert git(job.bare, "rev-parse", "develop").decode().strip() == candidate
    assert git(job.bare, "rev-list", "--count", f"{job.head}..develop") == b"1\n"
    assert git(job.bare, "ls-tree", "develop", "--", TASK_PATH) == b""
    assert git(job.bare, "show", f"develop:openspec/changes/archive/2026-12-23-task-3/specs/group/example/spec.md") == DELTA.encode()
    assert b"retain Preserve" in git(job.bare, "show", f"develop:{BASE_SPEC}")
    assert await finalization.finalize_one(settings, store) and not folder.exists()
    assert await finalization.finalize_one(settings, store) and not workspace.exists()


@pytest.mark.parametrize("problem", ["unchanged", "out-of-scope", "unrelated", "unsafe-file", "new-head", "canceled"])
async def test_repair_leaves_cleanup_blocked_without_publication(store, settings, workspace, blocked_spec_repair, problem):
    job = blocked_spec_repair
    turn = await start_repair(store, settings, job)
    folder = spec_repair_files.workspace(settings, job.token)
    canonical = folder / "canonical" / BASE_SPEC
    if problem == "canceled":
        markup = spec_repair_runs.keyboard(job.token, "cancel")
        await store.finish_delivery(PendingReply(777, -42, TOPIC, "Repair started", "command", markup), 801, 1)
        cancel = f"specrepair:cancel:{job.token}"
        assert await spec_repair_runs.callback(settings, store, IncomingMessage(777, -42, TOPIC, 7, ""), 801, cancel) == (
            "Spec repair canceled."
        )
        cleanup = await spec_repair_agent.next_turn(store.engine, int(time()), 600)
        runtime = Mock()
        runtime.observe.return_value = RunEvent("running")
        await spec_repair_agent.process(store.engine, runtime, cleanup)
        runtime.stop.assert_called_once()
    else:
        if problem == "out-of-scope":
            (folder / "canonical/unrelated.md").write_text("Not an allowed path", encoding="utf-8")
        if problem == "unrelated":
            canonical.write_text(CANONICAL.replace("retain Preserve", "remove unrelated behavior"), encoding="utf-8")
        if problem == "unsafe-file":
            canonical.unlink()
            canonical.symlink_to(folder / "inputs/live" / BASE_SPEC)
        if problem == "new-head":
            canonical.write_text(CANONICAL, encoding="utf-8")
            commit(job.checkout, "keep.txt", b"New upstream work.\n")
            git(job.checkout, "push", str(job.bare), "develop")
        await worker_result(store, turn, {"summary": "Attempted repair."})
    head = git(job.bare, "rev-parse", "develop")
    assert await finalization.finalize_one(settings, store)
    assert git(job.bare, "rev-parse", "develop") == head and workspace.exists()
    async with store.engine.connect() as conn:
        row = await spec_repair_runs.latest(conn, 3)
        assert row.state == ("canceled" if problem == "canceled" else "failed")
        assert (await conn.exec_driver_sql("SELECT state FROM finalization_steps WHERE step='spec'")).scalar_one() == "blocked"


async def test_manual_retry_invalidates_old_repair_offer(store, settings, blocked_spec_repair):
    job = blocked_spec_repair
    async with store.engine.begin() as conn:
        await finalization_runs.retry(conn, 3)
    assert await finalization.finalize_one(settings, store)
    start = f"specrepair:start:{job.token}"
    assert "unavailable" in await spec_repair_runs.callback(settings, store, IncomingMessage(731, -42, TOPIC, 7, ""),
                                                            800, start)
    async with store.engine.connect() as conn:
        row = await spec_repair_runs.latest(conn, 3)
        assert row.state == "offered" and row.token != job.token


@pytest.mark.parametrize("code", ["archive_error", "archive_target_exists", "archive_validation_failed", "archive_spec_update_failed"])
async def test_non_repairable_diagnostics_are_not_forwarded(code):
    report = {"archive": None, "status": [{"code": code, "message": "Permission denied: secret-token"}]}
    assert repair_diagnostic(report) is None


async def test_repair_cannot_bypass_a_live_scenario_conflict():
    live = CANONICAL.replace("retain Modify.", "retain Modify.\n\n#### Scenario: Parallel addition\n- **WHEN** used\n- **THEN** preserved")
    synced = CANONICAL.replace("retain Modify", "change the retained text")
    with pytest.raises(Blocked, match="drop existing scenarios"):
        spec_repair_files.verify_scenarios(BASE_SPEC, live.encode(), synced.encode(), DELTA.encode())


@pytest.mark.parametrize("tamper", ["edit", "duplicate", "invent", "remove", "preamble", "move"])
async def test_repair_rejects_altered_or_duplicate_preservation(tamper):
    omitted = "#### Scenario: Concurrent update\n- **WHEN** deployed\n- **THEN** keep this exact line"
    live = CANONICAL.replace("retain Modify.", "retain Modify.\n\n" + omitted).encode()
    delta = DELTA.encode()
    staged = spec_repair_files.reconstruct(BASE_SPEC, live, delta)
    assert staged.count(omitted.encode()) == 1
    assert b"### Requirement: Preserved scenarios for Modify" in staged
    spec_repair_files.verify_scope(BASE_SPEC, live, staged, delta)
    if tamper == "edit":
        staged = staged.replace(b"keep this exact line", b"change the behavior")
    elif tamper == "duplicate":
        staged += b"\n" + omitted.encode()
    elif tamper == "invent":
        staged += requirement("Invented", "change unrelated behavior").encode()
    elif tamper == "remove":
        staged = staged.replace(omitted.encode(), b"")
    elif tamper == "preamble":
        staged = staged.replace(b"An example", b"Another example")
    elif tamper == "move":
        staged = staged.replace(b"Preserved scenarios for Modify", b"Preserved scenarios for Remove")
    with pytest.raises(Blocked):
        spec_repair_files.verify_scope(BASE_SPEC, live, staged, delta)
