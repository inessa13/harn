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
    assert update == (task_id, -42, 11, f"Task #{task_id} registered.", 0)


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
