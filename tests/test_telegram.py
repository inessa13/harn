import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from aiogram.types import Update
from sqlalchemy.exc import OperationalError

from harn.config import Settings
from harn.storage import Store
from harn.telegram import deliver_one, handle_update, poll_updates
from tests.fixtures import CATALOG


def event(number, text, *, chat_id=-42, user_id=7, thread_id=10, is_topic=True):
    return Update.model_validate(
        {
            "update_id": number,
            "message": {
                "message_id": number,
                "date": 1234567890,
                "text": text,
                "chat": {"id": chat_id, "type": "supergroup", "is_forum": True},
                "from": {"id": user_id, "is_bot": False, "first_name": "Тест"},
                "is_topic_message": is_topic,
                "message_thread_id": thread_id,
            },
        }
    )


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "tasks.db"
        self.settings = Settings(
            _env_file=None,
            bot_token="test",
            chat_id=-42,
            allowed_user_ids=[7],
            meta_repo_url="https://example.org/meta",
            database_path=self.path,
        )
        self.store = await Store.open(self.path)
        self.addAsyncCleanup(self.store.engine.dispose)
        self.bot = Mock(spec=Bot)
        self.catalog = self.enterContext(patch("harn.telegram.load_catalog", return_value=CATALOG))

    async def handle(self, update):
        await handle_update(update, self.settings, self.store)

    async def test_rejects_unauthorized_messages_before_loading_catalog(self):
        for fields in (
            {"chat_id": -43},
            {"user_id": 8},
            {"is_topic": False},
            {"thread_id": 1},
            {"thread_id": None},
        ):
            await self.handle(event(1, "repos: api\nОписание", **fields))
        self.catalog.assert_not_called()
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM processed_updates").fetchone(), (0,))
        self.assertFalse(await deliver_one(self.bot, self.store))

    async def test_corrected_request_after_invalid_alias_or_missing_url(self):
        for thread, alias, reason in (
            (10, "missing", "Неизвестный алиас «missing»"),
            (20, "local", "«local» не задан URL"),
        ):
            with self.subTest(alias=alias):
                await self.handle(event(thread, f"repos: api, {alias}\nОписание", thread_id=thread))
                self.assertTrue(await deliver_one(self.bot, self.store))
                response = self.bot.send_message.await_args.kwargs
                self.assertEqual(
                    (response["chat_id"], response["message_thread_id"]), (-42, thread)
                )
                self.assertIn(reason, response["text"])
                with sqlite3.connect(self.path) as db:
                    self.assertIsNone(
                        db.execute("SELECT id FROM tasks WHERE thread_id=?", (thread,)).fetchone()
                    )

                await self.handle(event(thread + 1, "repos: api\nИсправлено", thread_id=thread))
                self.assertTrue(await deliver_one(self.bot, self.store))
                with sqlite3.connect(self.path) as db:
                    [(task_id, state)] = db.execute(
                        "SELECT id, state FROM tasks WHERE thread_id=?", (thread,)
                    )
                self.assertEqual(state, "NEW")
                self.bot.send_message.assert_awaited_with(
                    chat_id=-42,
                    message_thread_id=thread,
                    text=f"Задача №{task_id} зарегистрирована.",
                )

    async def test_confirmation_retried_after_restart(self):
        message = event(5, "repos: api, ui\nОписание")
        await self.handle(message)
        self.bot.send_message.side_effect = TelegramNetworkError(
            SendMessage(chat_id=-42, text=""),
            "Нет связи",
        )
        with patch("harn.telegram.time", return_value=100):
            self.assertTrue(await deliver_one(self.bot, self.store))
            self.assertFalse(await deliver_one(self.bot, self.store))
        first_send = self.bot.send_message.await_args
        await self.store.engine.dispose()
        self.store = await Store.open(self.path)
        self.addAsyncCleanup(self.store.engine.dispose)
        self.catalog.reset_mock()
        await self.handle(message)
        self.catalog.assert_not_called()
        self.bot.send_message.side_effect = None
        with patch("harn.telegram.time", return_value=130):
            self.assertTrue(await deliver_one(self.bot, self.store))
            self.assertFalse(await deliver_one(self.bot, self.store))
        self.assertEqual(self.bot.send_message.await_args_list, [first_send, first_send])
        with sqlite3.connect(self.path) as db:
            [(task_id,)] = db.execute("SELECT id FROM tasks")
        self.assertEqual(
            first_send.kwargs,
            {
                "chat_id": -42,
                "message_thread_id": 10,
                "text": f"Задача №{task_id} зарегистрирована.",
            },
        )

    async def test_polling_retries_uncommitted_update(self):
        class EndPolling(Exception):
            pass

        first = event(24, "repos: api\nОдин")
        second = event(25, "repos: ui\nДва", thread_id=11)
        self.bot.get_updates.side_effect = [[first, second], [second], EndPolling]
        register = self.store.register
        fail_once = True

        async def write(message, description, projects):
            nonlocal fail_once
            if message.update_id == 25 and fail_once:
                fail_once = False
                raise OperationalError("write", None, Exception("Тестовый сбой"))
            return await register(message, description, projects)

        with (
            patch.object(self.store, "register", side_effect=write),
            patch("harn.telegram.asyncio.sleep", new_callable=AsyncMock),
            self.assertRaises(EndPolling),
        ):
            await poll_updates(self.bot, self.settings, self.store)
        offsets = [call.kwargs["offset"] for call in self.bot.get_updates.await_args_list]
        self.assertEqual(offsets, [None, 25, 26])
        self.assertTrue(await self.store.was_processed(24))
        self.assertTrue(await self.store.was_processed(25))
