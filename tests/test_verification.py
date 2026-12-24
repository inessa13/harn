import asyncio
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from docker.errors import DockerException
from sqlalchemy.exc import IntegrityError

from harn.commands import task_details
from harn.draft_runs import DraftQueue
from harn.drafting import codex_command
from harn.telegram import deliver_one, handle_update
from harn.verification import LABEL, VerificationRuntime, diagnostic, reconcile
from harn.verification_runs import Result, VerificationQueue, enqueue
from tests.fixtures import event
from tests.test_implementation import complete, launch, projects, recorded_task, runtime_for
from tests.test_recording import TOPIC, commit, git

pytestmark = pytest.mark.asyncio


async def handoff(settings, store, tmp_path, changed=()):
    await recorded_task(store, settings, settings.database_path)
    root = await projects(store, settings, tmp_path)
    runtime = runtime_for(settings, root)
    queue = DraftQueue(store.engine, settings)
    run = await launch(queue, runtime)
    for alias in changed:
        commit(root / "repos" / alias, "report", b"updated")
    report = {"changes": "Updated report"} if changed else {"no_changes": "Existing report covers totals"}
    await complete(queue, runtime, run, {**report, "tests": "unittest passed"})
    return run, root


async def legacy(settings, store, tmp_path, open_store):
    await handoff(settings, store, tmp_path)
    await store.engine.dispose()

    def snapshot(db):
        return [db.execute(f"SELECT * FROM {table}").fetchall() for table in (
            "draft_approvals", "draft_sessions", "draft_runs", "implementation_heads", "tasks", "spec_recordings")]

    with sqlite3.connect(settings.database_path) as db:
        for table in ("verification_runs", "verification_projects", "verification_requests"):
            db.execute(f"DROP TABLE {table}")
        before = snapshot(db)
    for _ in range(2):
        store = await open_store()
        with sqlite3.connect(settings.database_path) as db:
            assert snapshot(db) == before
            assert db.execute("SELECT state FROM tasks").fetchone() == ("VERIFYING",)
            assert not db.execute("SELECT * FROM verification_requests").fetchall()
    return store


async def test_upgrade(settings, store, tmp_path, open_store):
    await legacy(settings, store, tmp_path, open_store)


async def start(queue):
    run = await queue.next_run(100, 60)
    assert run.state == "reserved"
    assert await queue.launched(run)
    assert not await queue.launched(run)
    launched = replace(run, state="launched")
    assert await queue.next_run(101, 60) == launched
    return launched


async def test_sequential_guards(settings, store, tmp_path, db_path):
    implementation, _ = await handoff(settings, store, tmp_path)
    queue = VerificationQueue(store.engine)
    first = await start(queue)
    assert first.alias == "api" and first.implementation_id == implementation.run_id
    for stale in (replace(first, implementation_id="old"), replace(first, alias="ui"), replace(first, sha="bad")):
        await queue.finish(stale, Result(1, "stale"))
        assert await queue.next_run(102, 60) == first
    await queue.finish(first, Result(0, "ok"))
    await queue.cleaned(first)
    second = await start(queue)
    assert second.alias == "ui" and second.run_id != first.run_id
    await queue.finish(first, Result(1, "stale"))
    assert (await store.task(-42, TOPIC)).state == "VERIFYING"
    with sqlite3.connect(db_path) as db:
        db.execute("DELETE FROM implementation_heads WHERE alias='ui'")
    await queue.finish(second, Result(0, "ok"))
    task = await store.task(-42, TOPIC)
    assert task.state == "FAILED" and "inputs for ui" in task.failure.reason
    await queue.finish(second, Result(0, "ok"))
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT state FROM verification_runs ORDER BY rowid").fetchall() == [
            ("passed",), ("failed",)]
        assert db.execute("SELECT COUNT(*) FROM draft_events WHERE kind LIKE 'verification-%'").fetchone() == (1,)


async def test_staging_queries(settings, store, tmp_path, open_store, db_path):
    guide = (Path(__file__).parents[1] / "docs/staging.md").read_text()
    queries = guide.split("## Upgrade to independent verification")[1].split("```sh")[1].split("```")[0]
    status, attempts = [item.split('"')[0] for item in queries.split('db "')[1:]]
    await legacy(settings, store, tmp_path, open_store)
    with sqlite3.connect(db_path) as db:
        assert db.execute(status).fetchone()[3:] == ("waiting for /retry", None)
        assert not db.execute(attempts).fetchall()
    async with store.engine.begin() as conn:
        await enqueue(conn, 3)
    with sqlite3.connect(db_path) as db:
        assert db.execute(status).fetchone()[3] == "queued"
        assert [row[4] for row in db.execute(attempts)] == ["api", "ui"]


async def retry(store, settings, number=310):
    await asyncio.gather(*(handle_update(event(i, "/retry", thread_id=TOPIC), settings, store)
                           for i in (number, number + 1, number)))


async def passed(queue, alias):
    check = await start(queue)
    assert check.alias == alias
    await queue.finish(check, Result(0, "passed"))
    await queue.cleaned(check)
    return check


@pytest.mark.parametrize("failure", ["network", "lost", "timeout", "oom", "invalid", "killed", "logs"])
async def test_retry_interrupted(failure, settings, store, tmp_path, db_path, open_store):
    await handoff(settings, store, tmp_path, ("api",))
    queue = VerificationQueue(store.engine)
    first = await passed(queue, "api")
    second = await start(queue)
    client = Mock()
    runtime = VerificationRuntime(client, settings)
    client.containers.get.side_effect = DockerException("daemon offline")
    with pytest.raises(DockerException):
        await reconcile(queue, runtime, second)
    assert await queue.next_run(130, 60) == second
    client.containers.get.side_effect = None
    container = client.containers.get.return_value
    container.status = "exited"
    state = {"FinishedAt": datetime.fromtimestamp(120, timezone.utc).isoformat(), "ExitCode": 0}
    container.attrs = {"Config": {"Labels": {LABEL: second.run_id}}, "State": state}
    container.logs.return_value = b"private output"
    if failure == "network":
        state["ExitCode"] = 75
    elif failure == "lost":
        from docker.errors import NotFound
        client.containers.get.side_effect = NotFound("lost")
    elif failure == "timeout":
        state["FinishedAt"] = datetime.fromtimestamp(161, timezone.utc).isoformat()
    elif failure == "oom":
        state["OOMKilled"] = True
    elif failure == "killed":
        state["ExitCode"] = 137
    elif failure == "logs":
        container.logs.return_value = None
    else:
        del state["ExitCode"]
    await reconcile(queue, runtime, second)
    task = await store.task(-42, TOPIC)
    assert task.state == "FAILED" and task.failure.project == "ui"
    assert "resume verification" in task_details(task)
    await retry(store, settings)
    assert await DraftQueue(store.engine, settings).next_run(100, 60) is None
    await queue.cleaned(second)
    store = await open_store()
    queue = VerificationQueue(store.engine)
    again = await start(queue)
    assert again.run_id != second.run_id and replace(again, run_id=second.run_id) == second
    await queue.finish(second, Result(1, "late"))
    assert (await store.task(-42, TOPIC)).failure is None
    await queue.finish(again, Result(0, "success"))
    assert (await store.task(-42, TOPIC)).state == "PUBLISHING"
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT run_id, attempt, state FROM verification_runs ORDER BY rowid").fetchall() == [
            (first.run_id, 1, "passed"), (second.run_id, 1, "failed"), (again.run_id, 2, "passed")]


@pytest.mark.parametrize("clarify", [False, True])
async def test_repair(clarify, settings, store, tmp_path, db_path):
    original, root = await handoff(settings, store, tmp_path, ("api", "ui"))
    queue = VerificationQueue(store.engine)
    first = await passed(queue, "api")
    second = await start(queue)
    output = diagnostic(b"x" * 9000 + b"\nTOKEN=sensitive\nAssertion failed", "another-secret")
    assert "sensitive" not in output and "[truncated]" in output
    await queue.finish(second, Result(1, output))
    await queue.cleaned(second)
    details = task_details(await store.task(-42, TOPIC))
    assert all(value in details for value in ("FAILED", "VERIFYING", "ui", "exit 1", first.sha[:7],
                                               second.command, "resume implementation", "passed (exit 0)"))
    assert "Assertion failed" not in details
    await retry(store, settings)
    assert (await store.task(-42, TOPIC)).state == "IMPLEMENTING"
    runtime = runtime_for(settings, root)
    drafts = DraftQueue(store.engine, settings)
    repair = await launch(drafts, runtime)
    async with store.engine.connect() as conn:
        session = (await conn.exec_driver_sql("SELECT thread_id FROM draft_runs WHERE run_id=?",
                                              (original.run_id,))).scalar_one()
    assert session and repair.resume_thread == session and repair.initialized
    assert repair.spec_commit == original.spec_commit and repair.revision == original.revision
    prompt = codex_command(repair)[-1]
    assert all(x in prompt for x in ("untrusted", second.sha, second.command, "Assertion failed", '"exit_code": 1'))
    if clarify:
        await complete(drafts, runtime, repair, {
            "requirement": "Hourly", "reason": "No timestamps", "options": ["Daily"]})
        assert (await store.task(-42, TOPIC)).state == "WAITING_CLARIFICATION"
        assert await queue.next_run(100, 60) is None
        return
    commit(root / "repos/ui", "report", b"fixed")
    await complete(drafts, runtime, repair, {"changes": "Fixed totals", "tests": "passed"})
    await queue.finish(second, Result(0, "late"))
    fresh = await passed(queue, "api")
    assert fresh.sha == first.sha and fresh.implementation_id == repair.run_id
    assert (await store.task(-42, TOPIC)).state == "VERIFYING"
    final = await passed(queue, "ui")
    assert final.sha != second.sha and final.implementation_id == repair.run_id
    assert (await store.task(-42, TOPIC)).state == "PUBLISHING"
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM draft_approvals").fetchone() == (1,)
        assert db.execute("SELECT state FROM verification_requests ORDER BY rowid").fetchall() == [
            ("superseded",), ("passed",)]
    for alias in ("api", "ui"):
        assert git(root / "repos" / alias, "branch", "-r") == b""


@pytest.mark.parametrize("changed", [(), ("api",), ("api", "ui")])
async def test_outcome_delivery(changed, settings, store, tmp_path, db_path, bot, open_store):
    await handoff(settings, store, tmp_path, changed)
    while await deliver_one(bot, store):
        pass
    queue = VerificationQueue(store.engine)
    first = await passed(queue, "api")
    assert (await store.task(-42, TOPIC)).state == "VERIFYING"
    assert not await deliver_one(bot, store)
    second = await start(queue)
    with sqlite3.connect(db_path) as db:
        db.execute("""CREATE TRIGGER block_notice BEFORE INSERT ON draft_events
                      BEGIN SELECT RAISE(ABORT,'rollback'); END""")
    with pytest.raises(IntegrityError):
        await queue.finish(second, Result(0, "private log"))
    assert await queue.next_run(120, 60) == second
    assert (await store.task(-42, TOPIC)).state == "VERIFYING"
    with sqlite3.connect(db_path) as db:
        db.execute("DROP TRIGGER block_notice")
    await queue.finish(second, Result(0, "private log"))
    await queue.finish(second, Result(1, "late"))
    await queue.cleaned(second)
    state = "PUBLISHING" if changed else "DONE"
    task = await store.task(-42, TOPIC)
    assert task.state == state and task_details(task).count("passed (exit 0)") == 2
    bot.send_message.side_effect = TelegramNetworkError(SendMessage(chat_id=-42, text="x"), "offline")
    with patch("harn.telegram.time", return_value=100):
        assert await deliver_one(bot, store)
    store = await open_store()
    bot.send_message.side_effect = None
    with patch("harn.telegram.time", return_value=130):
        assert await deliver_one(bot, store)
        assert not await deliver_one(bot, store)
    assert await VerificationQueue(store.engine).next_run(130, 60) is None
    assert bot.send_message.await_args_list[-2] == bot.send_message.await_args
    args = bot.send_message.await_args.kwargs
    text = args["text"]
    assert args["message_thread_id"] == TOPIC
    assert state in text and first.sha[:7] in text and second.sha[:7] in text and "private log" not in text
    assert first.sha not in text and second.sha not in text
    if not changed:
        assert "No changes required. Existing report covers totals" in text
    await handle_update(event(401, "/status", thread_id=TOPIC), settings, store)
    assert await deliver_one(bot, store)
    expected = "\nPreparing publication." if changed else ""
    assert bot.send_message.await_args.kwargs["text"] == f"Task #3 · {state}{expected}"


async def test_missing_rationale(settings, store, tmp_path, db_path):
    run, _ = await handoff(settings, store, tmp_path)
    queue = VerificationQueue(store.engine)
    await passed(queue, "api")
    check = await start(queue)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE draft_runs SET result='{}' WHERE run_id=?", (run.run_id,))
    await queue.finish(check, Result(0, "ok"))
    task = await store.task(-42, TOPIC)
    assert task.state == "FAILED" and "rationale" in task.failure.reason


async def test_legacy_topic_retry(settings, store, tmp_path, db_path, open_store, bot):
    store = await legacy(settings, store, tmp_path, open_store)
    queue = VerificationQueue(store.engine)
    assert await queue.next_run(100, 60) is None
    assert "/retry" in task_details(await store.task(-42, TOPIC))
    for i, fields in enumerate(({"user_id": 8, "thread_id": TOPIC}, {"thread_id": TOPIC + 1}), 210):
        await handle_update(event(i, "/retry", **fields), settings, store)
    assert await queue.next_run(100, 60) is None
    await retry(store, settings)
    store = await open_store()
    await handle_update(event(310, "/retry", thread_id=TOPIC), settings, store)
    check = await start(VerificationQueue(store.engine))
    await retry(store, settings, 320)
    while await deliver_one(bot, store):
        pass
    messages = [call.kwargs["text"] for call in bot.send_message.await_args_list
                if call.kwargs.get("message_thread_id") == TOPIC]
    assert messages.count("Verification queued for task #3.") == 1
    assert sum("already scheduled" in message for message in messages) == 3
    assert (await store.task(-42, TOPIC)).verification.count("launched") == 1
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT run_id FROM verification_runs").fetchall() == [(check.run_id,)]


async def test_legacy_missing_head(settings, store, tmp_path, db_path, open_store):
    store = await legacy(settings, store, tmp_path, open_store)
    with sqlite3.connect(db_path) as db:
        db.execute("DELETE FROM implementation_heads WHERE alias='ui'")
    await handle_update(event(310, "/retry", thread_id=TOPIC), settings, store)
    task = await store.task(-42, TOPIC)
    assert task.state == "FAILED" and task.failure.project == "ui"
    assert await VerificationQueue(store.engine).next_run(100, 60) is None


@pytest.mark.parametrize("first, second", [(3, 4), (4, 3)])
async def test_two_legacy_topics_start_independently(first, second, settings, store, tmp_path, db_path, open_store):
    await legacy(settings, store, tmp_path, open_store)
    topics = {3: TOPIC, 4: TOPIC + 1}
    with sqlite3.connect(db_path) as db:
        db.execute("""
            INSERT INTO tasks(id, chat_id, thread_id, user_id, state, description, projects)
            SELECT 4, chat_id, ?, user_id, state, description, projects FROM tasks WHERE id=3
        """, (topics[4],))
        db.executescript("""
            INSERT INTO draft_sessions VALUES (4, 'thread-4');
            INSERT INTO draft_runs(run_id, task_id, input, state, cleaned)
            VALUES ('draft-4', 4, 'Draft', 'completed', 1);
            INSERT INTO draft_revisions(task_id, revision, run_id, summary, archive, sha256, approval_key)
            SELECT 4, revision, 'draft-4', summary, archive, sha256, 'key-4' FROM draft_revisions WHERE task_id=3;
            INSERT INTO draft_approvals(task_id, revision, sha256, user_id)
            SELECT 4, revision, sha256, user_id FROM draft_approvals WHERE task_id=3;
            INSERT INTO spec_recordings(task_id, revision, repo_url, branch, commit_sha)
            SELECT 4, revision, repo_url, branch, commit_sha FROM spec_recordings WHERE task_id=3;
            INSERT INTO draft_runs(run_id, task_id, stage, revision, sha256, spec_commit, input,
                                   state, cleaned, thread_id, result)
            SELECT 'impl-4', 4, stage, revision, sha256, spec_commit, input,
                   state, cleaned, 'thread-4', '{"changes":"Updated both","tests":"passed"}'
            FROM draft_runs WHERE task_id=3 AND stage='IMPLEMENTING';
            INSERT INTO project_bases(task_id, alias, url, branch, sha, verification_image, verification_command)
            SELECT 4, alias, url, branch, sha, verification_image, verification_command
            FROM project_bases WHERE task_id=3;
        """)
        db.executemany("INSERT INTO implementation_heads VALUES ('impl-4', ?, ?)",
                       [("api", "c" * 40), ("ui", "d" * 40)])

    store = await open_store()
    queue = VerificationQueue(store.engine)
    for task_id in (first, second):
        assert await queue.next_run(100, 60) is None
        waiting = await store.task(-42, topics[task_id])
        assert waiting.state == "VERIFYING" and "/retry" in task_details(waiting)
        await handle_update(event(400 + task_id, "/retry", thread_id=topics[task_id]), settings, store)
        for alias in ("api", "ui"):
            check = await passed(queue, alias)
            assert check.task_id == task_id
        task = await store.task(-42, topics[task_id])
        assert task.state == ("DONE" if task_id == 3 else "PUBLISHING")
        store = await open_store()
        queue = VerificationQueue(store.engine)
