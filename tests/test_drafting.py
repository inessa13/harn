import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from time import time
from unittest.mock import AsyncMock, Mock, call
from uuid import uuid4

import pytest
from docker.errors import DockerException, ImageNotFound, NotFound
from requests.exceptions import ReadTimeout
from sqlalchemy.exc import IntegrityError, OperationalError

from harn.draft_runs import DraftQueue
from harn.drafting import DraftError, RuntimeRunner, draft_result, process_run
from tests.fixtures import event
from tests.fixtures import handle_draft_update as handle_update


@pytest.mark.asyncio
async def test_upgrade_does_not_dispatch_until_topic_retry(db_path, open_store, settings, catalog):
    db_path.parent.mkdir()
    projects = json.dumps({"api": "https://github.com/example/api", "ui": "https://bitbucket.org/example/ui"})
    with sqlite3.connect(db_path) as db:
        db.executescript("""
            CREATE TABLE tasks(id INTEGER PRIMARY KEY, chat_id, thread_id, user_id, state,
                description, projects, created_at, latest_failure, preparation_attempt DEFAULT 1,
                UNIQUE(chat_id, thread_id));
            CREATE TABLE project_bases(task_id, alias, url, branch, sha, verification_image,
                verification_command, PRIMARY KEY(task_id,alias));
        """)
        for task_id in (1, 2):
            db.execute("INSERT INTO tasks VALUES (?, -42, ?, 7, 'SPEC_DRAFTING', ?, ?, NULL, NULL, 1)",
                       (task_id, task_id + 9, f"Draft {task_id}", projects))
            db.executemany("INSERT INTO project_bases VALUES (?, ?, ?, 'main', ?, 'node', 'test')",
                           [(task_id, alias, url, f"sha-{alias}") for alias, url in json.loads(projects).items()])
        tasks = db.execute("SELECT * FROM tasks ORDER BY id").fetchall()
        bases = db.execute("SELECT * FROM project_bases ORDER BY task_id, alias").fetchall()

    store = await open_store()
    queue = DraftQueue(store.engine, settings)
    assert await queue.next_run(100, 40) is None
    await asyncio.gather(*(handle_update(event(n, "/retry"), settings, store) for n in (1, 2)))
    await store.engine.dispose()
    store = await open_store()
    await handle_update(event(1, "/retry"), settings, store)
    queue = DraftQueue(store.engine, settings)
    runs = await asyncio.gather(queue.next_run(100, 40), queue.next_run(105, 40))
    assert runs[0] == runs[1]
    assert runs[0].task_id == 1 and runs[0].input == "Draft 1" and runs[0].projects == ["api", "ui"]
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT task_id, state FROM draft_runs").fetchall() == [(1, "reserved")]
        assert db.execute("SELECT id,chat_id,thread_id,user_id,state,description,projects,created_at,latest_failure,"
                          "preparation_attempt FROM tasks ORDER BY id").fetchall() == tasks
        assert db.execute("SELECT start_mode FROM tasks ORDER BY id").fetchall() == [(None,), (None,)]
        assert db.execute("SELECT * FROM project_bases ORDER BY task_id, alias").fetchall() == bases


@pytest.mark.asyncio
async def test_preparation_and_draft_enqueue_commit_together(settings, store, catalog, db_path):
    await handle_update(event(1), settings, store)
    job = await store.claim_preparation()
    with sqlite3.connect(db_path) as db:
        db.execute("""CREATE TRIGGER no_draft BEFORE INSERT ON draft_runs
                      BEGIN SELECT RAISE(ABORT,'test rollback'); END""")
    with pytest.raises(IntegrityError):
        await store.finish_preparation(job, None)
    assert (await store.task(-42, 10)).state == "PREPARING"
    with sqlite3.connect(db_path) as db:
        db.execute("DROP TRIGGER no_draft")
    await store.finish_preparation(job, None)
    await store.finish_preparation(job, None)
    assert (await store.task(-42, 10)).drafting == "queued"
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM draft_runs").fetchone() == (1,)


def output(thread_id, message):
    return b"\n".join(json.dumps(event).encode() for event in [
        {"type": "thread.started", "thread_id": thread_id},
        {"type": "item.completed", "item": {"type": "agent_message", "text": message}},
        {"type": "turn.completed"},
    ])


@pytest.mark.parametrize("message", [None, "plain text", "[]", "{}", '{"questions":[]}', '{"summary":" "}',
                                     '{"questions":[42]}', '{"summary":"ok","extra":0}',
                                     json.dumps({"questions": ["x" * 4097]}),
                                     json.dumps({"questions": ["\ud800"]}), json.dumps({"summary": "\ud800"})])
def test_rejects_invalid_draft(message):
    with pytest.raises(DraftError):
        draft_result(output(str(uuid4()), message))


@pytest.mark.parametrize("resource", ["image", "network"])
@pytest.mark.asyncio
async def test_missing_docker_resource_names_the_setting(draft_meta, resource, store, settings, catalog, monkeypatch):
    await handle_update(event(1), settings, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 100)
    client = Mock()
    client.containers.get.side_effect = NotFound("container missing")
    if resource == "image":
        client.containers.create.side_effect = ImageNotFound("image missing")
        name = settings.worker_image
    else:
        client.networks.get.side_effect = NotFound("network missing")
        name = settings.worker_network
    monkeypatch.setattr("harn.drafting.worker_mounts", lambda settings, run: [])
    await process_run(queue, RuntimeRunner(client, settings), run)
    task = await store.task(-42, 10)
    assert task.state == "FAILED" and f"{resource} '{name}' is missing" in task.failure.reason
    await handle_update(event(2, "/retry"), settings, store)
    assert (await store.task(-42, 10)).drafting == "queued"


@pytest.mark.asyncio
async def test_retry_old_failed_launch_after_upgrade(settings, store, open_store, catalog, db_path):
    await handle_update(event(1, thread_id=55), settings, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(100, 20)
    reason = "The configured drafting image or network is missing."
    await queue.finish(run, error=reason)
    await store.engine.dispose()
    with sqlite3.connect(db_path) as db:
        db.execute("ALTER TABLE draft_runs DROP COLUMN failed_from")
    store = await open_store()
    # A restart must preserve the failed attempt until a member requests a retry.
    assert (await store.task(-42, 55)).state == "FAILED"
    await asyncio.gather(*(handle_update(event(n, "/retry", thread_id=55), settings, store) for n in (2, 3)))
    await store.engine.dispose()
    store = await open_store()
    await handle_update(event(2, "/retry", thread_id=55), settings, store)
    task = await store.task(-42, 55)
    assert task.state == "SPEC_DRAFTING" and task.failure is None
    queue = DraftQueue(store.engine, settings)
    cleanup = await queue.next_run(500, 20)
    assert cleanup.run_id == run.run_id and cleanup.state == "failed"
    await queue.cleaned(cleanup)
    retry = await queue.next_run(500, 20)
    assert retry.run_id != run.run_id and retry.task_id == task.id == run.task_id
    assert retry.deadline == 520 and retry.input == run.input and retry.projects == run.projects
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT state, error FROM draft_runs ORDER BY rowid").fetchall() == [
            ("failed", reason), ("reserved", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("ending", "error"), [
    ("completed", None), ("lost", "missing"), ("nonzero", "code 7"),
    ("bad", "invalid JSON"), ("timeout", "timed out"), ("late", "timed out"),
])
async def test_restart_and_collection(draft_meta, ending, error, settings, store, catalog, open_store, db_path):
    await handle_update(event(1), settings, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    now = int(time())
    run = await queue.next_run(now, 600)
    thread_id = str(uuid4())
    runtime = Mock()
    container = runtime.create.return_value
    runtime.find.return_value = None
    container.status = "created"
    await process_run(queue, runtime, run)
    container.start.assert_called_once()
    container.status = "running"
    container.logs.return_value = output(thread_id, '{"questions":["Which branch?"]}')
    runtime.find.return_value = container
    await store.engine.dispose()
    queue = DraftQueue((await open_store()).engine, settings)
    run = await queue.next_run(now, 600)
    assert run.state == "launched"
    await process_run(queue, runtime, run)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT thread_id FROM draft_sessions").fetchone() == (thread_id,)
        if ending in {"late", "timeout"}:
            db.execute("UPDATE draft_runs SET deadline = ?", (now - 5,))
    if ending == "lost":
        runtime.find.return_value = None
    elif ending != "timeout":
        container.status = "exited"
        container.attrs = {"State": {"ExitCode": 7 if ending == "nonzero" else 0,
                                     "FinishedAt": datetime.now(timezone.utc).isoformat()}}
        if ending == "bad":
            container.logs.return_value += b"\nnot an event"

    run = await queue.next_run(now, 600)
    await process_run(queue, runtime, run)
    await process_run(queue, runtime, run)
    container.remove.assert_not_called()
    await store.engine.dispose()
    queue = DraftQueue((await open_store()).engine, settings)
    await process_run(queue, runtime, await queue.next_run(now, 600))
    if ending == "timeout":
        container.stop.assert_called()
    if ending != "lost":
        container.remove.assert_called_once()
    with sqlite3.connect(db_path) as db:
        [(state, thread, reason, result, cleaned)] = db.execute(
            "SELECT state, thread_id, error, result, cleaned FROM draft_runs").fetchall()
        assert cleaned and thread == thread_id
        if error:
            assert state == "failed" and error in reason and result is None
            assert db.execute("SELECT state FROM tasks").fetchone() == ("FAILED",)
        else:
            assert state == "completed" and json.loads(result) == {"questions": ["Which branch?"]}
    assert await queue.next_run(now, 600) is None
    if error:
        await handle_update(event(2, "/retry"), settings, store)
        assert (await store.task(-42, 10)).state == "SPEC_DRAFTING"
        retry = await queue.next_run(now, 600)
        assert retry.input == run.input and retry.resume_thread == thread_id


@pytest.mark.asyncio
async def test_lost_create_response_reuses_container(draft_meta, store, settings, catalog):
    await handle_update(event(1), settings, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 100)
    runtime = Mock()
    runtime.find.return_value = None
    runtime.create.side_effect = ReadTimeout()
    with pytest.raises(ReadTimeout):
        await process_run(queue, runtime, run)
    assert (await store.task(-42, 10)).drafting == "reserved"
    container = Mock(status="created")
    runtime.find.return_value = container
    await process_run(queue, runtime, await queue.next_run(int(time()), 100))
    runtime.create.assert_called_once()
    container.start.assert_called_once()
    assert (await store.task(-42, 10)).drafting == "launched"


@pytest.mark.asyncio
async def test_scheduler_reports_retry_cause_and_recovers(store, settings, catalog, monkeypatch, caplog):
    from harn import drafting

    await handle_update(event(1), settings, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 100)
    busy = OperationalError("UPDATE ...", ("private task data",), sqlite3.OperationalError("database is locked"))
    monkeypatch.setattr(queue, "next_run", AsyncMock(side_effect=[
        busy, run, run, run, busy, asyncio.CancelledError(),
    ]))
    client = Mock()
    container = Mock(status="created")
    client.containers.get.side_effect = [ReadTimeout("inspect timed out"), container]
    monkeypatch.setattr(drafting.docker, "from_env", Mock(side_effect=[
        DockerException("permission denied opening socket"), client,
    ]))
    sleep = AsyncMock()
    monkeypatch.setattr(drafting.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await drafting.schedule(settings, queue)

    context = f"task={run.task_id} run={run.run_id} state=reserved"
    assert f"Docker connection error ({context}): DockerException: permission denied opening socket" in caplog.text
    assert f"Docker API error ({context}): ReadTimeout: inspect timed out" in caplog.text
    assert caplog.text.count("SQLite error (polling queue): OperationalError: database is locked") == 2
    assert "private task data" not in caplog.text
    assert sleep.await_args_list == [call(2), call(4), call(8), call(1), call(2)]
    container.start.assert_called_once()
    client.containers.create.assert_not_called()
    client.close.assert_called_once()


@pytest.mark.asyncio
async def test_scheduler_ownership_moves_after_shutdown(store, settings, monkeypatch):
    from harn import drafting

    owners = asyncio.Queue()

    async def observe(settings, queue):
        owners.put_nowait(queue.engine)
        await asyncio.Event().wait()

    monkeypatch.setattr(drafting, "schedule", observe)
    first = asyncio.create_task(drafting.run_drafting(settings, store))
    second = asyncio.create_task(drafting.run_drafting(settings, store))
    try:
        assert await asyncio.wait_for(owners.get(), 2) is store.engine
        await asyncio.sleep(0)
        assert owners.empty()
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        assert await asyncio.wait_for(owners.get(), 2) is store.engine
    finally:
        first.cancel()
        second.cancel()
        await asyncio.gather(first, second, return_exceptions=True)
