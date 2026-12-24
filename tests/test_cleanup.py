import sqlite3
from time import time
from unittest.mock import patch

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError
from aiogram.methods import DeleteMessages, EditMessageText

from harn.cleanup import cleanup_one
from harn.storage import MESSAGE_LIFETIME
from harn.intake import IncomingMessage
from harn.telegram import deliver_one, handle_update
from tests.fixtures import event


pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("catalog")]


def tracked(db_path):
    with sqlite3.connect(db_path) as db:
        return db.execute(
            "SELECT chat_id, thread_id, message_id FROM topic_messages ORDER BY chat_id, thread_id, message_id"
        ).fetchall()


async def finish(bot, store):
    while await cleanup_one(bot, store):
        pass


async def confirm_cleanup(store, bot, update_id, thread_id=10):
    assert await deliver_one(bot, store)
    result = await store.resolve_cleanup(IncomingMessage(-update_id, -42, thread_id, 7, ""), update_id, 'yes', bot.send_message.return_value.message_id)
    assert result == "Cleanup confirmed."
    assert await cleanup_one(bot, store)  # Remove confirmation buttons.


async def test_tracking_and_expiry(settings, store, bot, db_path):
    now = int(time())
    events = [
        event(1, None, date=now - MESSAGE_LIFETIME + 1, message_id=33,
              photo=[{"file_id": "p", "file_unique_id": "u", "width": 2, "height": 2}], user_id=99),
        event(2, None, message_id=34, thread_id=11),
        event(3, None, message_id=35, date=now - MESSAGE_LIFETIME),
        event(4, None, message_id=36, forum_topic_created={"name": "New", "icon_color": 1}),
        event(5, None, thread_id=None, is_topic=False), event(6, None, chat_id=-43),
        event(7, "ignored", message_id=37, sender_chat={"id": -42, "type": "supergroup"}),
    ]
    with patch("harn.storage.time", return_value=now):
        for update in [*events, events[0]]:
            await handle_update(update, settings, store)
        await handle_update(event(8, "repos: api\n" + "x" * 4060, message_id=39), settings, store)
        await deliver_one(bot, store)
        await handle_update(event(9, "/details", message_id=40), settings, store)
        await deliver_one(bot, store)
        expected = [(-42, 1, 5)] + [(-42, 10, n) for n in [33, 37, 39, 40, 800, 801]] + [(-42, 11, 34)]
        assert tracked(db_path) == expected
    with patch("harn.storage.time", return_value=now + 1):
        await store.expire_messages()
    assert tracked(db_path) == [item for item in expected if item != (-42, 10, 33)]


@pytest.mark.parametrize("fields", [
    {"chat_id": -43}, {"user_id": 99},
])
async def test_cleanup_access(settings, store, bot, fields):
    await handle_update(event(1, "/clearchat", **fields), settings, store, bot)
    assert not await cleanup_one(bot, store)
    if fields.get("is_topic") is False:
        assert await deliver_one(bot, store)
        args = bot.send_message.await_args.kwargs
        assert "dedicated topic" in args["text"] and "message_thread_id" not in args
    else:
        assert not await deliver_one(bot, store)
    bot.get_chat_member.assert_not_awaited()
    bot.delete_messages.assert_not_awaited()


async def test_no_rights_then_ordinary_member_in_empty_topic(settings, store, bot, db_path):
    await handle_update(event(31, "/clearchat"), settings, store)
    await confirm_cleanup(store, bot, 31)
    bot.get_chat_member.return_value.can_delete_messages = False
    await finish(bot, store)
    bot.delete_messages.assert_not_awaited()
    assert tracked(db_path) == [(-42, 10, 31), (-42, 10, 800)]
    assert not await deliver_one(bot, store)
    assert "can_delete_messages" in bot.edit_message_text.await_args.kwargs["text"]

    bot.get_chat_member.return_value.can_delete_messages = True
    bot.send_message.return_value = event(811).message
    await handle_update(event(32, "/clearchat", message_id=810), settings, store)
    await confirm_cleanup(store, bot, 32)
    await finish(bot, store)
    assert all(call.kwargs == {"chat_id": -42, "user_id": bot.id} for call in bot.get_chat_member.await_args_list)
    bot.delete_messages.assert_awaited_once_with(chat_id=-42, message_ids=[31, 800, 810])
    assert tracked(db_path) == [(-42, 10, 811)]
    assert await store.task(-42, 10) is None
    await handle_update(event(33), settings, store)
    assert (await store.task(-42, 10)).id == 1


async def test_partial_batch_isolates_rejected_ids_and_stops_on_lost_rights(settings, store, bot, db_path):
    for i in range(31, 34):
        await handle_update(event(i, None), settings, store)
    await handle_update(event(34, "/clearchat"), settings, store)
    await confirm_cleanup(store, bot, 34)

    async def delete(chat_id, message_ids):
        method = DeleteMessages(chat_id=chat_id, message_ids=message_ids)
        if 32 in message_ids:
            raise TelegramBadRequest(method, "message can't be deleted")
        if 34 in message_ids:
            raise TelegramForbiddenError(method, "permissions changed")
        return True

    bot.delete_messages.side_effect = delete
    await finish(bot, store)
    calls = [call.kwargs["message_ids"] for call in bot.delete_messages.await_args_list]
    assert calls == [[31, 32, 33, 34], [31], [32], [33], [34]]
    assert tracked(db_path) == [(-42, 10, 32), (-42, 10, 34), (-42, 10, 800)]
    assert not await deliver_one(bot, store)
    assert "Partial" in bot.edit_message_text.await_args.kwargs["text"]
    assert "can_delete_messages" in bot.edit_message_text.await_args.kwargs["text"]


async def test_restart_replay_cutoff_and_partial_result(settings, store, open_store, bot, db_path):
    # The update IDs deliberately differ from the Telegram message IDs.
    await handle_update(event(5001, message_id=201), settings, store)
    bot.send_message.return_value = event(202).message
    await deliver_one(bot, store)
    now = int(time())
    for message_id in range(203, 307):
        await store.track_message(-42, 10, message_id, now)
    await handle_update(event(5002, None, thread_id=11, message_id=307), settings, store)
    clear = event(5010, "/clearchat", message_id=310)
    await handle_update(clear, settings, store)
    bot.send_message.return_value = event(800).message
    await confirm_cleanup(store, bot, 5010)
    assert not await deliver_one(bot, store)

    # Telegram's batch API skips absent messages and returns success.
    present = set(range(201, 307)) | {310, 311}
    present.remove(205)

    async def delete(chat_id, message_ids):
        method = DeleteMessages(chat_id=chat_id, message_ids=message_ids)
        if message_ids[0] == 301 and bot.delete_messages.await_count == 2:
            raise TelegramNetworkError(method, "connection lost")
        if 303 in message_ids:
            raise TelegramBadRequest(method, "message can't be deleted")
        present.difference_update(message_ids)
        return True

    bot.delete_messages.side_effect = delete
    with patch("harn.storage.time", return_value=now):
        assert await cleanup_one(bot, store)
        assert bot.delete_messages.await_args.kwargs["message_ids"] == list(range(201, 301))
        assert await cleanup_one(bot, store)  # Network failure before the second batch commits.
        assert not await cleanup_one(bot, store)
    await store.engine.dispose()
    store = await open_store()
    await handle_update(event(5011, None, message_id=311), settings, store)
    await handle_update(clear, settings, store)
    with patch("harn.storage.time", return_value=now + 30):
        await finish(bot, store)
    assert present == {303, 311}
    assert tracked(db_path) == [(-42, 10, 303), (-42, 10, 311), (-42, 10, 800), (-42, 11, 307)]
    batches = [call.kwargs["message_ids"] for call in bot.delete_messages.await_args_list]
    assert max(map(len, batches)) == 100
    assert all(min(batch) >= 301 for batch in batches[1:])

    reply = bot.edit_message_text.await_args.kwargs
    assert reply["message_id"] == 800 and "Partial cleanup" in reply["text"]
    await handle_update(clear, settings, store)
    assert not await cleanup_one(bot, store) and not await deliver_one(bot, store)
    assert (-42, 10, 312) not in tracked(db_path)
    await handle_update(event(5012, "/status", message_id=313), settings, store)
    assert await deliver_one(bot, store)
    assert bot.send_message.await_args.kwargs["text"] == "Task #1 · NEW · waiting for start selection"


async def test_batch_rechecks_age_after_retry(settings, store, bot):
    now = int(time())
    with patch("harn.storage.time", return_value=now):
        await handle_update(event(1, None, message_id=99, date=now - MESSAGE_LIFETIME + 10), settings, store)
        await handle_update(event(2, "/clearchat", message_id=100), settings, store)
        await confirm_cleanup(store, bot, 2)
        method = DeleteMessages(chat_id=-42, message_ids=[99, 100])
        bot.delete_messages.side_effect = TelegramNetworkError(method, "offline")
        assert await cleanup_one(bot, store)
        bot.delete_messages.assert_awaited_once_with(chat_id=-42, message_ids=[99, 100])
    bot.delete_messages.side_effect = None
    with patch("harn.storage.time", return_value=now + 30):
        await finish(bot, store)
    bot.delete_messages.assert_awaited_with(chat_id=-42, message_ids=[100])
    assert not await deliver_one(bot, store)
    assert "uncertain outcome" in bot.edit_message_text.await_args.kwargs["text"]


@pytest.mark.parametrize("permanent", [False, True])
async def test_final_edit_survives_restart_and_retries_without_reposting(settings, store, open_store, bot, db_path,
                                                                         caplog, permanent):
    await handle_update(event(1000, "/clearchat", message_id=1000), settings, store)
    await confirm_cleanup(store, bot, 1000)
    assert await cleanup_one(bot, store)
    bot.delete_messages.assert_awaited_once_with(chat_id=-42, message_ids=[1000])
    assert await cleanup_one(bot, store)
    await store.engine.dispose()
    store = await open_store()
    method = EditMessageText(chat_id=-42, message_id=800, text="Cleanup complete")
    bot.edit_message_text.side_effect = TelegramNetworkError(method, "offline")
    assert await cleanup_one(bot, store)
    final_edit = bot.edit_message_text.await_args.kwargs
    assert final_edit["message_id"] == 800 and final_edit["text"].startswith("Cleanup complete")
    assert not await cleanup_one(bot, store)
    assert not await deliver_one(bot, store)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE cleanup_prompts SET edit_at=0")
    await store.engine.dispose()
    store = await open_store()
    bot.edit_message_text.side_effect = TelegramBadRequest(method, "message to edit not found") if permanent else None
    assert await cleanup_one(bot, store)
    assert final_edit == bot.edit_message_text.await_args.kwargs
    assert ("Cannot edit cleanup prompt" in caplog.text) == permanent
    assert not await cleanup_one(bot, store)
    assert not await deliver_one(bot, store)
    bot.send_message.assert_awaited_once()
