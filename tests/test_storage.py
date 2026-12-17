import asyncio
import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from sqlalchemy.exc import IntegrityError

from harn.intake import IncomingMessage, TaskRequest
from harn.storage import Store
from tests.fixtures import CATALOG


class StorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "data" / "harn.db"
        self.store = await Store.open(self.path)
        self.addAsyncCleanup(self.store.engine.dispose)

    async def register(self, message):
        request = TaskRequest.parse(message.text)
        return await self.store.register(message, request.description, request.projects(CATALOG))

    async def test_registration_survives_reopen(self):
        description = "  Для задачи\nнужны изменения.\n"
        for index, aliases in enumerate((["api"], ["api", "ui"]), start=1):
            message = IncomingMessage(
                index, -42, 10 + index, 7, f"repos: {', '.join(aliases)}\n{description}"
            )
            task_id = await self.register(message)
            await self.store.engine.dispose()
            with sqlite3.connect(self.path) as db:
                state, text, projects = db.execute(
                    "SELECT state, description, projects FROM tasks WHERE id=?",
                    (task_id,),
                ).fetchone()
                update = db.execute(
                    "SELECT task_id, chat_id, thread_id, reply, next_attempt_at "
                    "FROM processed_updates WHERE update_id=?",
                    (index,),
                ).fetchone()
            self.assertEqual((state, text), ("NEW", description))
            self.assertEqual(json.loads(projects), {a: CATALOG[a]["url"] for a in aliases})
            self.assertEqual(
                update, (task_id, -42, 10 + index, f"Задача №{task_id} зарегистрирована.", 0)
            )

    async def test_failure_to_queue_confirmation_rolls_back_task(self):
        with sqlite3.connect(self.path) as db:
            db.execute("""
                CREATE TRIGGER fail_reply BEFORE INSERT ON processed_updates BEGIN
                    SELECT RAISE(ABORT, 'test');
                END
            """)
        with self.assertRaises(IntegrityError):
            await self.register(IncomingMessage(1, -42, 10, 7, "repos: api\nОписание"))
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM processed_updates").fetchone(), (0,))

    async def test_replayed_update_keeps_original_task_and_reply(self):
        message = IncomingMessage(17, -42, 20, 7, "repos: api, ui\nИсходный текст")
        task_id = await self.register(message)
        await self.store.engine.dispose()
        self.store = await Store.open(self.path)
        self.addAsyncCleanup(self.store.engine.dispose)
        replay = replace(message, text="repos: ui\nИзменённый текст")
        self.assertEqual(await self.register(replay), task_id)
        with sqlite3.connect(self.path) as db:
            [(saved_id, description, projects)] = db.execute(
                "SELECT id, description, projects FROM tasks"
            )
            self.assertEqual(
                (saved_id, description, list(json.loads(projects))),
                (task_id, "Исходный текст", ["api", "ui"]),
            )
            self.assertEqual(
                db.execute("SELECT task_id FROM processed_updates").fetchall(), [(task_id,)]
            )

    async def test_competing_updates_in_one_topic(self):
        messages = [
            IncomingMessage(21, -42, 30, 7, "repos: api\nПервое описание"),
            IncomingMessage(22, -42, 30, 9, "repos: ui\nВторое описание"),
        ]
        first, second = await asyncio.gather(*(self.register(m) for m in messages))
        self.assertEqual(first, second)
        with sqlite3.connect(self.path) as db:
            [(task_id, author, description, projects)] = db.execute(
                "SELECT id, user_id, description, projects FROM tasks"
            )
            self.assertEqual(task_id, first)
            self.assertIn(
                (author, description, list(json.loads(projects))),
                [(7, "Первое описание", ["api"]), (9, "Второе описание", ["ui"])],
            )
            self.assertEqual(
                db.execute(
                    "SELECT update_id, task_id FROM processed_updates ORDER BY update_id"
                ).fetchall(),
                [(21, first), (22, first)],
            )
