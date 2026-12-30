import logging
import sqlite3
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from aiogram.types import Update
from sqlalchemy.exc import OperationalError

from harn.catalog import CatalogUnavailable
from harn.telegram import deliver_one, handle_update, poll_updates
from tests.fixtures import event


pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("catalog")]


@pytest.fixture
def intake_log(caplog):
    caplog.set_level(logging.INFO, logger="harn.telegram")
    return caplog


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"chat_id": -43}, "chat ID does not match HARN_CHAT_ID"),
        ({"user_id": 8}, "user is not in HARN_ALLOWED_USER_IDS"),
        ({"is_topic": False}, "outside a dedicated forum topic"),
        ({"is_forum": False}, "outside a dedicated forum topic"),
        ({"thread_id": 1}, "outside a dedicated forum topic"),
        ({"thread_id": None}, "outside a dedicated forum topic"),
        ({"user_id": None}, "missing sender"),
        ({"is_bot": True}, "sent by a bot"),
        ({"is_bot": True, "sender_chat": {"id": -42, "type": "supergroup"}}, "sent on behalf of a chat"),
        ({"text": None}, "message has no text"),
    ],
)
async def test_logs_skipped_messages_before_loading_catalog(
    settings, store, bot, catalog, intake_log, fields, reason,
):
    await handle_update(event(1, **fields), settings, store)
    receipt = (
        f"Received message update_id=1 chat_id={fields.get('chat_id', -42)} "
        f"thread_id={fields.get('thread_id', 10)} user_id={fields.get('user_id', 7)}"
    )
    assert intake_log.record_tuples == [
        ("harn.telegram", logging.INFO, receipt),
        ("harn.telegram", logging.INFO, f"Skipped message update_id=1 — {reason}"),
    ]
    catalog.assert_not_called()
    with sqlite3.connect(settings.database_path) as db:
        assert db.execute("SELECT count(*) FROM tasks").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM processed_updates").fetchone() == (0,)
    assert not await deliver_one(bot, store)


async def test_logs_update_without_message(settings, store, intake_log):
    await handle_update(Update(update_id=3), settings, store)
    assert intake_log.messages == ["Skipped update update_id=3 — no message"]


@pytest.mark.parametrize(
    ("text", "reply_reason", "log_reason"),
    [
        ("Sample request", "Enter project aliases", "missing alias or description separator"),
        ("repos: \nSample request", "alias", "empty project alias"),
        ("repos: api", "description", "missing task description"),
        ("repos: api, secret-alias\nSample request", "'secret-alias'", "unknown project alias"),
        ("repos: local\nSample request", "'local' has no URL", "project has no URL"),
    ],
)
async def test_corrected_request_after_rejection(settings, store, bot, intake_log, text, reply_reason, log_reason):
    await handle_update(event(10, text), settings, store)
    assert ("harn.telegram", logging.INFO, f"Request rejected update_id=10 — {log_reason}") in intake_log.record_tuples
    assert "Sample request" not in intake_log.text
    assert "secret-alias" not in intake_log.text
    assert await deliver_one(bot, store)
    response = bot.send_message.await_args.kwargs
    assert (response["chat_id"], response["message_thread_id"]) == (-42, 10)
    assert reply_reason in response["text"]
    with sqlite3.connect(settings.database_path) as db:
        assert db.execute("SELECT id FROM tasks").fetchone() is None

    description = "Исправлено"
    await handle_update(event(11, f"api: {description}"), settings, store)
    assert await deliver_one(bot, store)
    with sqlite3.connect(settings.database_path) as db:
        [(task_id, state, saved_description)] = db.execute("SELECT id, state, description FROM tasks WHERE thread_id=10")
    assert (state, saved_description) == ("NEW", description)
    assert ("harn.telegram", logging.INFO, f"Request accepted update_id=11 task_id={task_id}") in intake_log.record_tuples
    assert description not in intake_log.text
    sent = bot.send_message.await_args.kwargs
    assert (sent["chat_id"], sent["message_thread_id"], sent["text"]) == (
        -42, 10, f"Task #{task_id} registered. How would you like to start?")
    assert [button.text for button in sent["reply_markup"].inline_keyboard[0]] == [
        "Explore", "Ask"]

    await handle_update(event(12, "repos: ui\nAnother request in this topic"), settings, store)
    assert f"Request accepted update_id=12 task_id={task_id}" in intake_log.messages


async def test_catalog_unavailable_logs_warning(settings, store, catalog, intake_log):
    catalog.side_effect = CatalogUnavailable()
    await handle_update(event(10, "repos: api\nSample request"), settings, store)
    assert ("harn.telegram", logging.WARNING, "Project catalog unavailable update_id=10") in intake_log.record_tuples
    assert await store.was_processed(10)
    assert "Sample request" not in intake_log.text


@pytest.mark.parametrize("text", ["api, WEB, API: Keep CASE", "api, WEB, API\nKeep CASE"])
async def test_mixed_case_registration_saves_original_keys_in_request_order(settings, store, catalog, text):
    catalog.return_value = {"web": {"url": "web-url"}, "Api": {"url": "api-url"}}
    await handle_update(event(1, text), settings, store)
    task = await store.task(-42, 10)
    assert (task.state, task.description) == ("NEW", "Keep CASE")
    assert list(task.projects.items()) == [("Api", "api-url"), ("web", "web-url")]


@pytest.mark.parametrize("second_entry", [{}, {"url": "private-other-url"}])
async def test_ambiguous_registration_rejects_entire_request(settings, store, bot, catalog, second_entry):
    catalog.return_value = {
        "web": {"url": "web-url"}, "API": {"url": "private-url", "verification_command": "private-check"},
        "api": second_entry,
    }
    await handle_update(event(1, "repos: web, API\nDo not register"), settings, store)
    assert await store.task(-42, 10) is None
    assert await deliver_one(bot, store)
    reply = bot.send_message.await_args.kwargs["text"]
    assert "Project alias 'API' is ambiguous: it matches 'API', 'api'." in reply
    assert "projects.toml" in reply and "private-" not in reply

    await handle_update(event(2, "WEB: Corrected request"), settings, store)
    assert (await store.task(-42, 10)).projects == {"web": "web-url"}


async def test_confirmation_retried_after_restart(settings, store, open_store, bot, catalog, intake_log):
    message = event(5, "repos: api, ui\nSample request")
    await handle_update(message, settings, store)
    bot.send_message.side_effect = TelegramNetworkError(SendMessage(chat_id=-42, text=""), "Connection lost")
    with patch("harn.telegram.time", return_value=100):
        assert await deliver_one(bot, store)
        assert not await deliver_one(bot, store)
    first_send = bot.send_message.await_args
    await store.engine.dispose()
    reopened = await open_store()
    catalog.reset_mock()
    intake_log.clear()
    await handle_update(message, settings, reopened)
    assert intake_log.messages == [
        "Received message update_id=5 chat_id=-42 thread_id=10 user_id=7",
        "Skipped message update_id=5 — update already processed",
    ]
    catalog.assert_not_called()
    bot.send_message.side_effect = None
    with patch("harn.telegram.time", return_value=130):
        assert await deliver_one(bot, reopened)
        assert not await deliver_one(bot, reopened)
    assert bot.send_message.await_args_list == [first_send, first_send]
    with sqlite3.connect(settings.database_path) as db:
        [(task_id,)] = db.execute("SELECT id FROM tasks")
    sent = first_send.kwargs
    assert (sent["chat_id"], sent["message_thread_id"], sent["text"]) == (
        -42, 10, f"Task #{task_id} registered. How would you like to start?")
    assert [button.text for button in sent["reply_markup"].inline_keyboard[0]] == ["Explore", "Ask"]


async def test_polling_retries_uncommitted_update(settings, store, bot, intake_log):
    class EndPolling(Exception):
        pass

    first = event(24, "repos: api\nOne")
    second = event(25, "repos: ui\nTwo", thread_id=11)
    bot.get_updates.side_effect = [[], [first, second], [second], EndPolling]
    register = store.register
    fail_once = True

    async def write(message, description, projects, notice):
        nonlocal fail_once
        if message.update_id == 25 and fail_once:
            fail_once = False
            raise OperationalError("write", None, Exception("Test failure"))
        return await register(message, description, projects, notice)

    with (
        patch.object(store, "register", side_effect=write),
        patch("harn.telegram.asyncio.sleep", new_callable=AsyncMock),
        pytest.raises(EndPolling),
    ):
        await poll_updates(bot, settings, store)
    assert [call.kwargs["offset"] for call in bot.get_updates.await_args_list] == [None, None, 25, 26]
    received = "Received message update_id=25 chat_id=-42 thread_id=11 user_id=7"
    assert intake_log.messages == [
        "Received message update_id=24 chat_id=-42 thread_id=10 user_id=7",
        "Request accepted update_id=24 task_id=1",
        received,
        "Retrying polling after OperationalError",
        received,
        "Request accepted update_id=25 task_id=2",
    ]
    assert await store.was_processed(24)
    assert await store.was_processed(25)
