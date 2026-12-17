import sqlite3
from unittest.mock import AsyncMock, Mock, patch

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from aiogram.types import Update
from sqlalchemy.exc import OperationalError

from harn.config import Settings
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


pytestmark = pytest.mark.asyncio


@pytest.fixture
def settings(db_path):
    return Settings(
        _env_file=None,
        bot_token="test",
        chat_id=-42,
        allowed_user_ids=[7],
        meta_repo_url="https://example.org/meta",
        database_path=db_path,
    )


@pytest.fixture
def bot():
    return Mock(spec=Bot)


@pytest.fixture(autouse=True)
def catalog(monkeypatch):
    loader = Mock(return_value=CATALOG)
    monkeypatch.setattr("harn.telegram.load_catalog", loader)
    return loader


async def test_rejects_unauthorized_messages_before_loading_catalog(settings, store, bot, catalog):
    for fields in (
        {"chat_id": -43},
        {"user_id": 8},
        {"is_topic": False},
        {"thread_id": 1},
        {"thread_id": None},
    ):
        await handle_update(event(1, "repos: api\nОписание", **fields), settings, store)
    catalog.assert_not_called()
    with sqlite3.connect(settings.database_path) as db:
        assert db.execute("SELECT count(*) FROM tasks").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM processed_updates").fetchone() == (0,)
    assert not await deliver_one(bot, store)


@pytest.mark.parametrize(
    ("alias", "reason"),
    [("missing", "Неизвестный алиас «missing»"), ("local", "«local» не задан URL")],
)
async def test_corrected_request_after_invalid_alias_or_missing_url(settings, store, bot, alias, reason):
    await handle_update(event(10, f"repos: api, {alias}\nОписание"), settings, store)
    assert await deliver_one(bot, store)
    response = bot.send_message.await_args.kwargs
    assert (response["chat_id"], response["message_thread_id"]) == (-42, 10)
    assert reason in response["text"]
    with sqlite3.connect(settings.database_path) as db:
        assert db.execute("SELECT id FROM tasks").fetchone() is None

    await handle_update(event(11, "repos: api\nИсправлено"), settings, store)
    assert await deliver_one(bot, store)
    with sqlite3.connect(settings.database_path) as db:
        [(task_id, state)] = db.execute("SELECT id, state FROM tasks WHERE thread_id=10")
    assert state == "NEW"
    bot.send_message.assert_awaited_with(
        chat_id=-42, message_thread_id=10, text=f"Задача №{task_id} зарегистрирована."
    )


async def test_confirmation_retried_after_restart(settings, store, open_store, bot, catalog):
    message = event(5, "repos: api, ui\nОписание")
    await handle_update(message, settings, store)
    bot.send_message.side_effect = TelegramNetworkError(SendMessage(chat_id=-42, text=""), "Нет связи")
    with patch("harn.telegram.time", return_value=100):
        assert await deliver_one(bot, store)
        assert not await deliver_one(bot, store)
    first_send = bot.send_message.await_args
    await store.engine.dispose()
    reopened = await open_store()
    catalog.reset_mock()
    await handle_update(message, settings, reopened)
    catalog.assert_not_called()
    bot.send_message.side_effect = None
    with patch("harn.telegram.time", return_value=130):
        assert await deliver_one(bot, reopened)
        assert not await deliver_one(bot, reopened)
    assert bot.send_message.await_args_list == [first_send, first_send]
    with sqlite3.connect(settings.database_path) as db:
        [(task_id,)] = db.execute("SELECT id FROM tasks")
    assert first_send.kwargs == {
        "chat_id": -42, "message_thread_id": 10, "text": f"Задача №{task_id} зарегистрирована."
    }


async def test_polling_retries_uncommitted_update(settings, store, bot):
    class EndPolling(Exception):
        pass

    first = event(24, "repos: api\nОдин")
    second = event(25, "repos: ui\nДва", thread_id=11)
    bot.get_updates.side_effect = [[first, second], [second], EndPolling]
    register = store.register
    fail_once = True

    async def write(message, description, projects):
        nonlocal fail_once
        if message.update_id == 25 and fail_once:
            fail_once = False
            raise OperationalError("write", None, Exception("Тестовый сбой"))
        return await register(message, description, projects)

    with (
        patch.object(store, "register", side_effect=write),
        patch("harn.telegram.asyncio.sleep", new_callable=AsyncMock),
        pytest.raises(EndPolling),
    ):
        await poll_updates(bot, settings, store)
    assert [call.kwargs["offset"] for call in bot.get_updates.await_args_list] == [None, 25, 26]
    assert await store.was_processed(24)
    assert await store.was_processed(25)
