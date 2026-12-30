import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from time import time
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from harn.commands import task_details
from harn.draft_runs import DraftQueue
from harn.drafting import checked_heads, codex_command, process_run, worker_mounts
from harn.inspect_checkouts import inspect_checkout
from harn.intake import IncomingMessage
from harn.recording import record_one
from harn.spec_recordings import RecordingQueue
from harn.storage import ProjectBase
from harn.telegram import deliver_one
from harn.workspace import ensure_scaffold, task_directory
from tests.fixtures import GIT_URLS, approval_event, event, write_change
from tests.fixtures import handle_draft_update as handle_update
from tests.test_drafting import output
from tests.test_recording import TOPIC, approve, commit, git, recordings, remote


pytestmark = pytest.mark.asyncio
COMMIT = ("a" * 40, "https://github.com/team/meta/commit/" + "a" * 40)


async def recorded_task(store, settings, db_path):
    await approve(store, db_path, settings)
    thread = str(uuid4())
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE draft_runs SET thread_id = ?", (thread,))
        db.execute("INSERT INTO draft_sessions VALUES (3, ?)", (thread,))
    recordings = RecordingQueue(store.engine)
    job = await recordings.next_recording()
    await recordings.finish(job, commit=COMMIT)
    await recordings.finish(job, commit=COMMIT)
    return thread, job


async def test_atomic_schedule(store, settings, db_path):
    await approve(store, db_path, settings)
    recordings = RecordingQueue(store.engine)
    job = await recordings.next_recording()
    with sqlite3.connect(db_path) as db:
        db.execute("""CREATE TRIGGER fail_queue BEFORE INSERT ON draft_runs
                      BEGIN SELECT RAISE(ABORT,'rollback'); END""")
    with pytest.raises(IntegrityError):
        await recordings.finish(job, commit=COMMIT)
    assert await recordings.next_recording() == job
    assert (await store.task(-42, TOPIC)).state == "RECORDING_SPEC"


async def test_legacy_retry_and_shared_slot(store, settings, db_path, open_store, catalog):
    thread, job = await recorded_task(store, settings, db_path)
    await store.engine.dispose()
    with sqlite3.connect(db_path) as db:
        db.execute("DELETE FROM draft_runs WHERE stage='IMPLEMENTING'")
        for column in ("stage", "revision", "sha256", "spec_commit", "initialized"):
            db.execute(f"ALTER TABLE draft_runs DROP COLUMN {column}")
        db.execute("DROP TABLE implementation_heads")
    store = await open_store()
    queue = DraftQueue(store.engine, settings)
    assert await queue.next_run(100, 60) is None
    await asyncio.gather(*(handle_update(event(i, "/retry", thread_id=TOPIC), settings, store) for i in (30, 31)))
    await handle_update(event(32), settings, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    settings.draft_models = (settings.draft_model, "other")
    await store.select_model(33, -42, "other")
    run = await queue.next_run(100, 60)
    assert run.task_id == 3 and run.implementing and run.resume_thread is None
    assert (run.revision, run.sha256, run.spec_commit, run.model) == (1, job.sha256, COMMIT[0], "other")
    await store.engine.dispose()
    store = await open_store()
    await handle_update(event(30, "/retry", thread_id=TOPIC), settings, store)
    await store.select_model(34, -42, settings.draft_model)
    queue = DraftQueue(store.engine, settings)
    assert await queue.next_run(120, 60) == run
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT stage, state FROM draft_runs ORDER BY rowid").fetchall() == [
            ("SPEC_DRAFTING", "completed"), ("IMPLEMENTING", "reserved"), ("SPEC_DRAFTING", "queued")]


async def projects(store, settings, tmp_path, *, use_saved=False):
    settings.workspace_root = tmp_path / "workspaces"
    root = task_directory(settings.workspace_root, 3)
    ensure_scaffold(root, 3)
    if not use_saved:
        with sqlite3.connect(settings.database_path) as db:
            db.execute("UPDATE tasks SET projects = ? WHERE id=3", (json.dumps(GIT_URLS),))
    else:
        assert (await store.task(-42, TOPIC)).projects == GIT_URLS
    for alias, url in GIT_URLS.items():
        path = root / "repos" / alias
        path.mkdir()
        git(path, "init", "-b", "ai/task-3")
        git(path, "remote", "add", "origin", url)
        commit(path, "report", b"original")
        sha = git(path, "rev-parse", "HEAD").decode().strip()
        await store.save_base(3, alias, ProjectBase(url, "main", sha, "python", "python -m unittest"))
    return root


def runtime_for(settings, root):
    def inspect(run):
        return checked_heads(run, {
            alias: inspect_checkout(root / "repos" / alias, "ai/task-3", base["sha"])
            for alias, base in run.bases.items()
        })

    runtime = Mock(settings=settings)
    runtime.inspect_heads.side_effect = inspect
    runtime.find.return_value = None
    runtime.create.return_value.status = "created"
    return runtime


async def launch(queue, runtime):
    run = await queue.next_run(int(time()), 120)
    await process_run(queue, runtime, run)
    run = await queue.next_run(int(time()), 120)
    assert run.state == "launched"
    return run


async def complete(queue, runtime, run, result):
    container = runtime.create.return_value
    runtime.find.return_value = container
    container.status = "exited"
    container.attrs = {"State": {"ExitCode": 0, "FinishedAt": datetime.now(timezone.utc).isoformat()}}
    thread = run.thread_id or run.resume_thread or str(uuid4())
    container.logs.return_value = output(thread, json.dumps(result))
    await process_run(queue, runtime, run)
    await process_run(queue, runtime, await queue.next_run(int(time()), 120))
    return thread


@pytest.mark.parametrize("changed", [(), ("api",), ("api", "ui")])
async def test_handoff(changed, settings, store, db_path, tmp_path, open_store, catalog):
    catalog.return_value = {alias: {"url": url} for alias, url in GIT_URLS.items()}
    for topic in (5, 6):
        await store.register(IncomingMessage(topic, -42, topic, 7, ""), "Unrelated", GIT_URLS)
    await handle_update(event(7, "all: Update the reports", thread_id=TOPIC), settings, store)
    assert (await store.task(-42, TOPIC)).projects == GIT_URLS
    catalog.return_value = dict(catalog.return_value, later={"url": "https://github.com/example/later"})
    assert await DraftQueue(store.engine, settings).next_run(int(time()), 60) is None
    thread, job = await recorded_task(store, settings, db_path)
    root = await projects(store, settings, tmp_path, use_saved=True)
    runtime = runtime_for(settings, root)
    queue = DraftQueue(store.engine, settings)
    run = await launch(queue, runtime)
    assert run.resume_thread is None and run.initialized
    assert {mount["Target"]: mount["ReadOnly"] for mount in worker_mounts(settings, run)
            if "/repos/" in mount["Target"]} == {"/task/repos/api": False, "/task/repos/ui": False}
    assert "python -m unittest" in codex_command(run)[-1]
    assert "Implementation is running" in task_details(await store.task(-42, TOPIC))
    for alias in changed:
        commit(root / "repos" / alias, "report", b"updated")
    report = {"changes": "Updated report"} if changed else {"no_changes": "Existing report meets all requirements"}
    report["tests"] = "unittest passed"
    implementation_thread = await complete(queue, runtime, run, report)
    await store.engine.dispose()
    store = await open_store()
    task = await store.task(-42, TOPIC)
    assert task.state == "VERIFYING"
    assert all(value in task_details(task) for value in report.values())
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT thread_id FROM draft_sessions WHERE task_id=3").fetchone() == (thread,)
        assert db.execute("SELECT thread_id FROM draft_runs WHERE run_id=?", (run.run_id,)).fetchone() == (implementation_thread,)
        assert implementation_thread != thread
        heads = dict(db.execute("SELECT alias, sha FROM implementation_heads WHERE run_id=?", (run.run_id,)))
        assert db.execute("SELECT archive FROM draft_revisions").fetchone() == (job.archive,)
        assert db.execute("SELECT reply FROM draft_events WHERE kind='implementation'").fetchall() == [
            (task.implementation_notice + "\n\nContext window occupancy: unavailable.",)]
        assert db.execute("SELECT implementation_id, task_id, revision, sha256, spec_commit, state "
                          "FROM verification_requests").fetchall() == [
            (run.run_id, 3, 1, job.sha256, COMMIT[0], "queued")]
        assert db.execute("SELECT alias, base, sha, verification_image, verification_command "
                          "FROM verification_projects ORDER BY position").fetchall() == [
            (alias, run.bases[alias]["sha"], heads[alias], "python", "python -m unittest") for alias in GIT_URLS]
    assert heads.keys() == GIT_URLS.keys()
    for alias, head in heads.items():
        assert head == git(root / "repos" / alias, "rev-parse", "HEAD").decode().strip()
        assert (head == run.bases[alias]["sha"]) == (alias not in changed)
        assert head[:7] in task_details(task) and head not in task_details(task)


@pytest.mark.parametrize("failure, reason", [
    ("dirty", "Uncommitted"), ("branch", "branch"), ("diverged", "descend"), ("origin", "origin"),
    ("pushurl", "origin"),
    ("invalid", "Codex must"), ("missing", "missing"), ("timeout", "timed out"), ("mismatch", "disagrees"),
])
async def test_failed_attempt_retries_in_place(failure, reason, settings, store, db_path, tmp_path):
    thread, _ = await recorded_task(store, settings, db_path)
    implementation_thread = None
    root = await projects(store, settings, tmp_path)
    runtime = runtime_for(settings, root)
    queue = DraftQueue(store.engine, settings)
    run = await launch(queue, runtime)
    change = root / "openspec/changes/task-3"
    (change / "tasks.md").write_text("progress")
    repo = root / "repos/ui"
    if failure == "dirty":
        (repo / "extra").touch()
    elif failure == "branch":
        git(repo, "checkout", "-b", "wrong")
    elif failure == "diverged":
        git(repo, "checkout", "--orphan", "unrelated")
        commit(repo, "report", b"unrelated")
        git(repo, "branch", "-M", "ai/task-3")
    elif failure == "origin":
        git(repo, "remote", "set-url", "origin", GIT_URLS["api"])
    elif failure == "pushurl":
        git(repo, "remote", "set-url", "--push", "origin", GIT_URLS["api"])
    if failure in {"missing", "timeout"}:
        if failure == "timeout":
            with sqlite3.connect(db_path) as db:
                db.execute("UPDATE draft_runs SET deadline=1 WHERE run_id=?", (run.run_id,))
            runtime.find.return_value = Mock(status="running")
            runtime.find.return_value.logs.return_value = b""
        await process_run(queue, runtime, await queue.next_run(int(time()), 120))
        await queue.cleaned(run)
    else:
        report = {"no_changes": "Already supported", "tests": "passed"}
        if failure == "invalid":
            report["tests"] = ""
        elif failure == "mismatch":
            report = {"changes": "Updated", "tests": "passed"}
        implementation_thread = await complete(queue, runtime, run, report)
    task = await store.task(-42, TOPIC)
    assert task.state == "FAILED" and task.failure.stage == "IMPLEMENTING"
    assert reason in task.failure.reason and reason in task_details(task)
    await asyncio.gather(*(handle_update(event(i, "/retry", thread_id=TOPIC), settings, store) for i in (31, 32)))
    retry = await launch(queue, runtime_for(settings, root))
    assert retry.run_id != run.run_id and retry.resume_thread == implementation_thread
    assert retry.resume_thread != thread
    assert retry.revision == run.revision and retry.initialized
    assert task.failure.reason in codex_command(retry)[-1]
    assert (change / "tasks.md").read_text() == "progress"
    with sqlite3.connect(db_path) as db:
        assert not db.execute("SELECT * FROM implementation_heads").fetchall()
        assert db.execute("SELECT state FROM draft_runs WHERE stage='IMPLEMENTING' ORDER BY rowid").fetchall() == [
            ("failed",), ("launched",)]


async def test_damaged_archive_never_launches(store, settings, db_path, tmp_path):
    await recorded_task(store, settings, db_path)
    root = await projects(store, settings, tmp_path)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE draft_revisions SET archive=x'00'")
    runtime = runtime_for(settings, root)
    queue = DraftQueue(store.engine, settings)
    await process_run(queue, runtime, await queue.next_run(int(time()), 120))
    runtime.create.assert_not_called()
    assert "hash" in (await store.task(-42, TOPIC)).failure.reason


async def hourly_to_daily(store, settings, db_path, tmp_path, remote, bot):
    bare, _ = remote("git@github.com:team/meta.git", "")
    orphan = write_change(tmp_path / "source", 3)
    files = {p.relative_to(orphan).as_posix(): p.read_bytes() for p in orphan.rglob("*.md")}
    files["design.md"] = b"Produce an hourly report."
    await approve(store, db_path, settings, files=files)
    thread = str(uuid4())
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE draft_runs SET thread_id = ?", (thread,))
        db.execute("INSERT INTO draft_sessions VALUES (3, ?)", (thread,))
    root = await projects(store, settings, tmp_path)
    recordings_queue = RecordingQueue(store.engine)
    assert await record_one(settings, recordings_queue)
    queue = DraftQueue(store.engine, settings)
    runtime = runtime_for(settings, root)
    run = await launch(queue, runtime)
    assert run.resume_thread is None
    partial = root / "repos/api/report"
    partial.write_text("unfinished")
    change = root / "openspec/changes/task-3"
    assert (change / "design.md").read_bytes() == files["design.md"]
    await complete(queue, runtime, run, {
        "requirement": "Hourly report", "reason": "Only daily totals exist", "options": ["Use daily reports"],
    })
    assert (await store.task(-42, TOPIC)).state == "WAITING_CLARIFICATION"
    bot.send_message.return_value = event(851, thread_id=TOPIC).message
    while await deliver_one(bot, store):
        pass
    question = next(c.kwargs for c in bot.send_message.await_args_list if "Only daily" in c.kwargs["text"])
    assert question["message_thread_id"] == TOPIC
    assert "Hourly report" in question["text"] and "Use daily reports" in question["text"]
    for i in (40, 41):
        await handle_update(event(i, "A daily report works", thread_id=TOPIC), settings, store)
    assert (await store.task(-42, TOPIC)).state == "SPEC_DRAFTING"
    runtime = runtime_for(settings, root)
    draft = await launch(queue, runtime)
    assert not draft.implementing and draft.resume_thread == thread
    assert "A daily report works" in draft.input and "Only daily totals exist" in draft.input
    assert all(m["ReadOnly"] for m in worker_mounts(settings, draft) if "/repos/" in m["Target"])
    (change / "design.md").write_text("Produce a daily report.")
    await complete(queue, runtime, draft, {"summary": "Replaced hourly with daily reports."})
    assert (await store.task(-42, TOPIC)).state == "WAITING_APPROVAL"
    assert await queue.next_run(100, 60) is None
    bot.send_message.return_value = event(852, thread_id=TOPIC).message
    while await deliver_one(bot, store):
        pass
    with sqlite3.connect(db_path) as db:
        key, = db.execute("SELECT approval_key FROM draft_revisions WHERE revision=2").fetchone()
    await handle_update(approval_event(50, "approve:" + key, message_id=852), settings, store)
    assert (await store.task(-42, TOPIC)).state == "RECORDING_SPEC"
    assert await queue.next_run(100, 60) is None
    assert await record_one(settings, recordings_queue)
    first, second = recordings(db_path)
    assert second[2] == first[4] != second[4]
    assert git(bare, "show", f"{second[4]}:openspec/changes/task-3/design.md") == b"Produce a daily report."
    (change / "design.md").write_text("stale")
    runtime = runtime_for(settings, root)
    resumed = await launch(queue, runtime)
    assert (resumed.task_id, resumed.revision, resumed.spec_commit, resumed.resume_thread) == (3, 2, second[4], None)
    assert partial.read_text() == "unfinished"
    assert (change / "design.md").read_text() == "Produce a daily report."
    return root, queue, runtime, resumed


async def test_hourly_to_daily(store, settings, db_path, tmp_path, remote, bot):
    root, queue, runtime, resumed = await hourly_to_daily(store, settings, db_path, tmp_path, remote, bot)
    commit(root / "repos/api", "report", b"daily")
    await complete(queue, runtime, resumed, {"changes": "Daily report", "tests": "Passed"})
    assert (await store.task(-42, TOPIC)).state == "VERIFYING"


@pytest.mark.parametrize("table", ["draft_events", "verification_projects"])
async def test_failure_rolls_back_entire_handoff(table, store, settings, db_path, tmp_path, open_store, bot):
    await recorded_task(store, settings, db_path)
    root = await projects(store, settings, tmp_path)
    runtime = runtime_for(settings, root)
    queue = DraftQueue(store.engine, settings)
    run = await launch(queue, runtime)
    with sqlite3.connect(db_path) as db:
        db.execute(f"""CREATE TRIGGER fail_notice BEFORE INSERT ON {table}
                      BEGIN SELECT RAISE(ABORT,'rollback'); END""")
    result = {"no_changes": "See existing report", "tests": "Passed"}
    with pytest.raises(IntegrityError):
        await complete(queue, runtime, run, result)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT state FROM tasks").fetchone() == ("IMPLEMENTING",)
        assert db.execute("SELECT state, result FROM draft_runs WHERE run_id=?", (run.run_id,)).fetchone() == (
            "launched", None)
        assert not db.execute("SELECT * FROM implementation_heads").fetchall()
        assert not db.execute("SELECT * FROM verification_requests").fetchall()
        db.execute("DROP TRIGGER fail_notice")
    await store.engine.dispose()
    store = await open_store()
    queue = DraftQueue(store.engine, settings)
    recovered = await queue.next_run(int(time()), 120)
    assert recovered.run_id == run.run_id
    await process_run(queue, runtime, recovered)
    await process_run(queue, runtime, recovered)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT implementation_id FROM verification_requests").fetchall() == [(run.run_id,)]
    await handle_update(event(77, "/details", thread_id=TOPIC), settings, store)
    await handle_update(event(78, "/status", thread_id=TOPIC), settings, store)
    while await deliver_one(bot, store):
        pass
    notices = [c.kwargs for c in bot.send_message.await_args_list if "See existing report" in c.kwargs["text"]]
    assert len(notices) == 2  # One notice and one /details reply.
    assert all(m["message_thread_id"] == TOPIC for m in notices)
    assert any(c.kwargs["text"].startswith("Task #3 · VERIFYING\nVerification:") for c in bot.send_message.await_args_list)


@pytest.mark.parametrize("oom, reason", [(True, "out-of-memory"), (False, "before completing")])
async def test_interrupted_worker_exits_zero_without_a_report(oom, reason, store, settings, db_path, tmp_path):
    thread, _ = await recorded_task(store, settings, db_path)
    root = await projects(store, settings, tmp_path)
    runtime = runtime_for(settings, root)
    queue = DraftQueue(store.engine, settings)
    run = await launch(queue, runtime)
    container = runtime.create.return_value
    runtime.find.return_value = container
    container.status = "exited"
    container.attrs = {"State": {"OOMKilled": oom, "ExitCode": 0,
                                 "FinishedAt": datetime.now(timezone.utc).isoformat()}}
    container.logs.return_value = output(thread, "incomplete").splitlines()[0]
    await process_run(queue, runtime, run)
    task = await store.task(-42, TOPIC)
    assert task.state == "FAILED" and task.failure.stage == "IMPLEMENTING"
    assert reason in task.failure.reason
    await process_run(queue, runtime, await queue.next_run(int(time()), 120))
    container.remove.assert_called_once_with(v=True)
