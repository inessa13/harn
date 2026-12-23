import asyncio
import json
import sqlite3
from dataclasses import replace

import pytest
from sqlalchemy.exc import IntegrityError

from harn.intake import IncomingMessage, TaskRequest
from tests.fixtures import CATALOG

pytestmark = pytest.mark.asyncio


async def register(store, message):
    request = TaskRequest.parse(message.text)
    return await store.register(message, request.description, request.projects(CATALOG))


@pytest.mark.parametrize("aliases", [["api"], ["api", "ui"]])
async def test_registration_survives_reopen(store, db_path, aliases):
    description = "  This task\nrequires changes.\n"
    message = IncomingMessage(1, -42, 11, 7, f"repos: {', '.join(aliases)}\n{description}")
    task_id = await register(store, message)
    await store.engine.dispose()
    with sqlite3.connect(db_path) as db:
        state, text, projects = db.execute(
            "SELECT state, description, projects FROM tasks WHERE id=?", (task_id,)
        ).fetchone()
        update = db.execute(
            "SELECT task_id, chat_id, thread_id, reply, next_attempt_at "
            "FROM processed_updates WHERE update_id=?", (message.update_id,)
        ).fetchone()
    assert (state, text) == ("NEW", description)
    assert json.loads(projects) == {alias: CATALOG[alias]["url"] for alias in aliases}
    assert update == (task_id, -42, 11, f"Task #{task_id} registered. How would you like to start?", 0)


async def test_failure_to_queue_confirmation_rolls_back_task(store, db_path):
    with sqlite3.connect(db_path) as db:
        db.execute("""
            CREATE TRIGGER fail_reply BEFORE INSERT ON processed_updates BEGIN
                SELECT RAISE(ABORT, 'test');
            END
        """)
    with pytest.raises(IntegrityError):
        await register(store, IncomingMessage(1, -42, 10, 7, "repos: api\nSample request"))
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM tasks").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM processed_updates").fetchone() == (0,)


async def test_replayed_update_keeps_original_task_and_reply(store, db_path, open_store):
    message = IncomingMessage(17, -42, 20, 7, "repos: api, ui\nOriginal text")
    task_id = await register(store, message)
    await store.engine.dispose()
    reopened = await open_store()
    replay = replace(message, text="repos: ui\nUpdated text")
    assert await register(reopened, replay) == task_id
    with sqlite3.connect(db_path) as db:
        [(saved_id, description, projects)] = db.execute("SELECT id, description, projects FROM tasks")
        assert (saved_id, description, list(json.loads(projects))) == (
            task_id, "Original text", ["api", "ui"]
        )
        assert db.execute("SELECT task_id FROM processed_updates").fetchall() == [(task_id,)]


async def test_competing_updates_in_one_topic(store, db_path):
    messages = [
        IncomingMessage(21, -42, 30, 7, "repos: api\nFirst description"),
        IncomingMessage(22, -42, 30, 9, "repos: ui\nSecond description"),
    ]
    first, second = await asyncio.gather(*(register(store, message) for message in messages))
    assert first == second
    with sqlite3.connect(db_path) as db:
        [(task_id, author, description, projects)] = db.execute(
            "SELECT id, user_id, description, projects FROM tasks"
        )
        assert task_id == first
        assert (author, description, list(json.loads(projects))) in [
            (7, "First description", ["api"]), (9, "Second description", ["ui"])
        ]
        assert db.execute(
            "SELECT update_id, task_id FROM processed_updates ORDER BY update_id"
        ).fetchall() == [(21, first), (22, first)]


async def test_previous_schema_twice_then_new_registration(db_path, open_store):
    db_path.parent.mkdir()
    with sqlite3.connect(db_path) as db:
        db.executescript("""
            CREATE TABLE tasks (id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL,
                thread_id INTEGER NOT NULL, user_id INTEGER NOT NULL, state TEXT NOT NULL,
                description TEXT NOT NULL, projects TEXT NOT NULL, UNIQUE(chat_id, thread_id));
            CREATE TABLE processed_updates (update_id INTEGER PRIMARY KEY,
                task_id INTEGER REFERENCES tasks(id), chat_id INTEGER NOT NULL,
                thread_id INTEGER NOT NULL, reply TEXT NOT NULL, next_attempt_at INTEGER DEFAULT 0);
            INSERT INTO tasks VALUES (1, -42, 10, 7, 'NEW', 'Old', '{"api":"url"}');
            INSERT INTO processed_updates VALUES (1500, 1, -42, 10, 'Task #1 registered.', 120);
        """)
    for _ in range(2):
        store = await open_store()
        task = await store.task(-42, 10)
        assert (task.id, task.description, task.created_at, task.projects) == (1, "Old", None, {"api": "url"})
        assert await store.project_bases(1) == {}
        with sqlite3.connect(db_path) as db:
            assert db.execute("SELECT preparation_attempt FROM tasks").fetchall() == [(0,)]
            assert db.execute("SELECT * FROM preparation_events").fetchall() == []
            assert db.execute("SELECT message_id FROM topic_messages").fetchall() == []
        assert await store.next_reply(119) is None
        assert (await store.next_reply(120)).text == "Task #1 registered."
        await store.engine.dispose()

    store = await open_store()
    message = IncomingMessage(1501, -42, 11, 7, "repos: api\nNew")
    assert await register(store, message) == 2
    first = await store.task(-42, 11)
    assert first.created_at.endswith("Z")
    await asyncio.sleep(0.01)
    for number in (1501, 1502):
        assert await register(store, replace(message, update_id=number, text="repos: ui\nChanged")) == 2
    await store.engine.dispose()
    assert await (await open_store()).task(-42, 11) == first


async def test_latest_execution_failure_scoped_to_task(store):
    message = IncomingMessage(31, -42, 10, 7, "repos: api\nFix")
    task_id = await register(store, message)
    await register(store, replace(message, update_id=32, thread_id=11))
    for project in ("api", None):
        await store.record_failure(task_id, "verify", f"Failed {project}", project)
        failure = (await store.task(-42, 10)).failure
        assert (failure.stage, failure.project, failure.reason) == ("verify", project, f"Failed {project}")
    assert (await store.task(-42, 11)).failure is None
    assert await store.task(-43, 10) is None
