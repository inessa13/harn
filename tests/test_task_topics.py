import asyncio
import sqlite3
from functools import partial
from time import time

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import EditForumTopic, EditMessageText, SendMessage

from harn import artifact_runs, finalization_runs, status, task_topics, topic_titles
from harn.artifact_deletion import cleanup_one
from harn.intake import IncomingMessage
from harn.telegram import deliver_one, edit_title, handle_update
from tests.fixtures import approval_event, event, release_event
from tests.test_artifact_deletion import TOPIC, accept, offer, read, seed_task, workspace


pytestmark = pytest.mark.asyncio
EDIT = EditForumTopic(chat_id=-42, message_thread_id=TOPIC)
EDIT_ANNOUNCEMENT = EditMessageText(chat_id=-42, message_id=800, text="Cleanup status")


async def drain(bot, store):
    while await deliver_one(bot, store):
        pass
    return bot.send_message.await_args.kwargs


async def general(bot, settings, store, number, text):
    await handle_update(event(number, text, thread_id=None, is_topic=False), settings, store, bot)


async def queue_finalization(store, db_path):
    seed_task(db_path, "RELEASED")
    async with store.engine.begin() as conn:
        await finalization_runs.enqueue(conn, 3, "branch:api", "branch", {})
        await finalization_runs.enqueue(conn, 3, "spec", "spec", {})
        await finalization_runs.enqueue(conn, 3, "workspace", "workspace", {})
        await finalization_runs.announce(conn, 3)


async def finish_step(store, step, detail):
    async with store.engine.begin() as conn:
        row = (await conn.exec_driver_sql("SELECT * FROM finalization_steps WHERE task_id=3 AND step=?", (step,))).one()
        await finalization_runs.finish(conn, row, detail)


async def test_cleanup_edits_latest_snapshot_across_restart(store, db_path, open_store, bot):
    await queue_finalization(store, db_path)
    assert await deliver_one(bot, store)
    assert "RELEASED to staging" in bot.send_message.await_args.kwargs["text"]
    assert not bot.send_message.await_args.kwargs.get("reply_markup")
    await finish_step(store, "branch:api", "Merged task branch removed.")
    await finish_step(store, "spec", "Specs archived: https://example.invalid/archive")
    store = await open_store()
    assert await deliver_one(bot, store)
    assert not await deliver_one(bot, store)
    update = bot.edit_message_text.await_args.kwargs
    assert update["message_id"] == 800 and "Workspace: pending" in update["text"]
    assert "branch removed" in update["text"] and "example.invalid/archive" in update["text"]
    assert not update["reply_markup"]
    await finish_step(store, "workspace", "Workspace removed.")
    assert await deliver_one(bot, store)
    update = bot.edit_message_text.await_args.kwargs
    assert "Release cleanup: complete." in update["text"] and task_topics.WARNING in update["text"]
    token = update["reply_markup"].inline_keyboard[-1][0].callback_data
    assert read(db_path, "SELECT token,message_id FROM topic_buttons") == [(token, 800)]
    assert not await task_topics.claim(store, IncomingMessage(701, -42, TOPIC, 7, ""), 799, token)
    assert bot.send_message.await_count == 1


async def test_cleanup_retries_edits_and_adopts_replacement(store, db_path, open_store, bot):
    await queue_finalization(store, db_path)
    await deliver_one(bot, store)
    await finish_step(store, "branch:api", "Merged task branch removed.")
    bot.edit_message_text.side_effect = TelegramRetryAfter(method=EDIT_ANNOUNCEMENT, message="Retry later", retry_after=10)
    assert await deliver_one(bot, store)
    assert bot.send_message.await_count == 1 and not await deliver_one(bot, store)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE cleanup_announcements SET next_attempt_at=0")
    bot.edit_message_text.side_effect = TelegramBadRequest(method=EDIT_ANNOUNCEMENT,
                                                           message="Bad Request: message to edit not found")
    assert await deliver_one(bot, store)
    assert bot.send_message.await_count == 1
    await finish_step(store, "spec", "Specs archived.")
    bot.send_message.return_value = event(801).message
    store = await open_store()
    assert await deliver_one(bot, store)
    replacement = bot.send_message.await_args.kwargs
    assert replacement["message_thread_id"] == TOPIC and "Specs archived." in replacement["text"]
    await finish_step(store, "workspace", "Workspace removed.")
    bot.edit_message_text.side_effect = None
    assert await deliver_one(bot, store)
    assert not await deliver_one(bot, store)
    assert bot.edit_message_text.await_args.kwargs["message_id"] == 801
    assert bot.send_message.await_count == 2


async def test_cleanup_missing_topic_stops_delivery(store, db_path, open_store, bot):
    await queue_finalization(store, db_path)
    await deliver_one(bot, store)
    await finish_step(store, "branch:api", "Merged task branch removed.")
    bot.edit_message_text.side_effect = TelegramBadRequest(method=EDIT_ANNOUNCEMENT, message="Bad Request: TOPIC_DELETED")
    assert await deliver_one(bot, store)
    assert read(db_path, "SELECT thread_id FROM missing_topics") == [(TOPIC,)]
    await finish_step(store, "spec", "Specs archived.")
    assert not await deliver_one(bot, await open_store())
    assert bot.send_message.await_count == 1


async def test_delete_button_binding_and_restart(settings, store, db_path, open_store, bot, workspace):
    seed_task(db_path, "FAILED")
    assert await accept(settings, store, bot, await offer(settings, store, bot)) == "Artifact cleanup queued."
    assert await cleanup_one(settings, store)
    result = await drain(bot, store)
    assert task_topics.WARNING in result["text"]
    keyboard = result["reply_markup"].inline_keyboard
    token = keyboard[-1][0].callback_data
    assert token.startswith("topicdel:")
    settings.allowed_user_ids = [7, 8]
    store = await open_store()
    assert "Failed tasks" not in await status.forum_status(store.engine, store.health, -42)
    for i, attrs in enumerate([{"topic": 111}, {"topic": 1}, {"actor": 9}, {"message_id": 777},
                               {"chat": -44}, {"is_bot": True}], 200):
        await handle_update(release_event(i, token, keyboard, **attrs), settings, store, bot)
    await handle_update(approval_event(230, token, message_id=800), settings, store, bot)
    await handle_update(release_event(231, token, []), settings, store, bot)
    bot.get_chat_member.return_value.can_delete_messages = False
    await handle_update(release_event(232, token, keyboard), settings, store, bot)
    assert "can_delete_messages" in bot.answer_callback_query.await_args.kwargs["text"]
    bot.delete_forum_topic.assert_not_awaited()
    bot.get_chat_member.return_value.can_delete_messages = True
    click = release_event(233, token, keyboard, actor=8)
    await asyncio.gather(*(handle_update(click, settings, store, bot) for _ in range(2)))
    store = await open_store()
    await handle_update(click, settings, store, bot)
    await handle_update(release_event(234, token, keyboard), settings, store, bot)
    bot.delete_forum_topic.assert_awaited_once_with(chat_id=-42, message_thread_id=TOPIC)
    assert read(db_path, "SELECT reason FROM missing_topics") == [("button",)]
    assert (await store.task(-42, TOPIC)).state == "DONE"
    assert not await topic_titles.sync_one(store.engine, -42, partial(edit_title, bot))
    assert "without topics" not in await status.forum_status(store.engine, store.health, -42)


@pytest.mark.parametrize("reason", ["TOPIC_DELETED", "TOPIC_ID_INVALID"])
async def test_forum_scan_and_general_recovery(store, bot, settings, db_path, open_store, workspace, reason):
    seed_task(db_path, "FAILED")
    edit = partial(edit_title, bot)
    assert await topic_titles.sync_one(store.engine, -42, edit)
    await handle_update(event(50, "/status", thread_id=TOPIC), settings, store, bot)
    assert not await topic_titles.refresh_status(store, -42, edit)
    await drain(bot, store)
    await general(bot, settings, store, 51, "/delete 3")
    assert "No confirmed" in (await drain(bot, store))["text"]
    bot.edit_forum_topic.reset_mock()
    bot.edit_forum_topic.side_effect = TelegramBadRequest(method=EDIT, message=f"Bad Request: {reason}")
    for number in (52, 53):
        await general(bot, settings, store, number, "/status")
    store = await open_store()
    assert await topic_titles.refresh_status(store, -42, edit)
    bot.edit_forum_topic.assert_awaited_once()
    assert not await topic_titles.refresh_status(store, -42, edit)
    for _ in range(2):
        assert await deliver_one(bot, store)
        report = bot.send_message.await_args.kwargs["text"]
        assert "#3 FAILED" in report and "/delete <id>" in report
        assert "Failed tasks" not in report and "synchronization failures" not in report
    assert workspace.exists()
    await general(bot, settings, store, 54, "/delete@HarnBot 3")
    prompt = await drain(bot, store)
    assert "message_thread_id" not in prompt and "Delete artifacts for task #3?" in prompt["text"]
    key = prompt["reply_markup"].inline_keyboard[0][0].callback_data
    settings.allowed_user_ids = [7, 8]
    assert await accept(settings, store, bot, key, 55, topic=None, actor=8) == artifact_runs.UNAVAILABLE
    assert await accept(settings, store, bot, key, 56, topic=TOPIC) == artifact_runs.UNAVAILABLE
    assert await accept(settings, store, bot, key, 57, topic=None) == "Artifact cleanup queued."
    assert await accept(settings, store, bot, key, 58, topic=None) == artifact_runs.UNAVAILABLE
    store = await open_store()
    assert await cleanup_one(settings, store)
    result = await drain(bot, store)
    assert result["text"] == "Task #3 cleanup: complete."
    assert "message_thread_id" not in result and "reply_markup" not in result
    assert not workspace.exists()
    await general(bot, settings, store, 59, "/status")
    assert await topic_titles.refresh_status(store, -42, edit)
    assert "#3" not in (await drain(bot, store))["text"]
    bot.edit_forum_topic.assert_awaited_once()


@pytest.mark.parametrize("error", [
    TelegramBadRequest(method=EDIT, message="Bad Request: TOPIC_CLOSED"),
    TelegramBadRequest(method=EDIT, message="Bad Request: CHANNEL_INVALID"),
    TelegramBadRequest(method=EDIT, message="Bad Request: message to edit not found"),
    TelegramForbiddenError(method=EDIT, message="Forbidden"),
    TelegramNetworkError(method=EDIT, message="offline"),
    TelegramRetryAfter(method=EDIT, message="Flood control", retry_after=20),
])
async def test_ambiguous_errors_never_allow_general_cleanup(store, settings, bot, db_path, error):
    seed_task(db_path, "DONE")
    bot.edit_forum_topic.side_effect = error
    await general(bot, settings, store, 60, "/delete 3")
    result = await drain(bot, store)
    assert "No confirmed" in result["text"] and "reply_markup" not in result
    assert read(db_path, "SELECT * FROM missing_topics") == []
    assert "synchronization failures: 1" in await status.forum_status(store.engine, store.health, -42)


async def test_delivery_missing_stops_retries_but_preserves_active_work(store, settings, db_path, bot):
    seed_task(db_path, "IMPLEMENTING")
    for number in (10, 11):
        await handle_update(event(number, "/status", thread_id=TOPIC), settings, store, bot)
    bot.send_message.side_effect = TelegramBadRequest(method=SendMessage(chat_id=-42, text="x"),
                                                    message="Bad Request: message thread not found")
    assert await deliver_one(bot, store)
    assert not await deliver_one(bot, store)
    bot.send_message.side_effect = None
    await general(bot, settings, store, 12, "/delete 3")
    assert (await drain(bot, store))["text"] == artifact_runs.BUSY
    report = await status.forum_status(store.engine, store.health, -42)
    assert "In-progress tasks: 1" in report and "#3 IMPLEMENTING" in report


async def test_finalization_offers_once_on_completion_and_again_on_request(store, settings, db_path, bot):
    seed_task(db_path, "DONE")
    async with store.engine.begin() as conn:
        for step in ("branch:api", "spec", "workspace"):
            await finalization_runs.enqueue(conn, 3, step, step, {})
        row = await finalization_runs.pending(conn)
        await finalization_runs.finish(conn, row, "Blocked", failed=True)
        await finalization_runs.retry(conn, 3)
        while row := await finalization_runs.pending(conn):
            await finalization_runs.finish(conn, row, "OK")
    await drain(bot, store)
    results = [call.kwargs for call in bot.send_message.await_args_list]
    assert len(results) == 1 and "Release cleanup: complete." in results[0]["text"]
    assert task_topics.WARNING in results[-1]["text"]
    assert "Delete topic" in results[-1]["reply_markup"].inline_keyboard[0][0].text
    await general(bot, settings, store, 250, "/status")
    assert await topic_titles.refresh_status(store, -42, partial(edit_title, bot))
    bot.edit_forum_topic.assert_not_awaited()
    await drain(bot, store)
    token = await offer(settings, store, bot, 251)
    assert token.startswith("topicdel:")
    keyboard = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE finalization_steps SET state='blocked' WHERE step='workspace'")
    await handle_update(release_event(252, token, keyboard), settings, store, bot)
    bot.delete_forum_topic.assert_not_awaited()


async def test_timeout_does_not_block_other_commands(store, settings, bot, db_path, monkeypatch):
    seed_task(db_path, "DONE")
    started = asyncio.Event()

    async def slow(*args):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(topic_titles, "CHECK_TIMEOUT", 0.4)
    await general(bot, settings, store, 30, "/status")
    scan = asyncio.create_task(topic_titles.refresh_status(store, -42, slow))
    await asyncio.wait_for(started.wait(), 2)
    await general(bot, settings, store, 31, "/help")
    assert "/help" in (await drain(bot, store))["text"]
    assert await scan
    assert "check incomplete" in (await drain(bot, store))["text"]
    assert not await store.next_reply(int(time()))


async def test_upgrade_and_lost_delete_response(store, settings, db_path, bot, open_store, monkeypatch):
    seed_task(db_path, "DONE")
    await store.engine.dispose()
    with sqlite3.connect(db_path) as db:
        db.execute("DROP VIEW task_topics")
        for table in ("missing_topics", "topic_buttons", "forum_checks", "cleanup_receipts"):
            db.execute(f"DROP TABLE {table}")
        db.execute("ALTER TABLE topic_titles DROP COLUMN checked_at")
        db.execute("ALTER TABLE artifact_prompts DROP COLUMN release_cleanup")
        db.execute("INSERT INTO artifact_jobs VALUES (3,'done',123,NULL)")
    store = await open_store()
    data = await offer(settings, store, bot)
    keyboard = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
    bot.delete_forum_topic.side_effect = TelegramNetworkError(method=EDIT, message="offline")
    click = release_event(202, data, keyboard)
    await handle_update(click, settings, store, bot)
    assert "/delete" in bot.answer_callback_query.await_args.kwargs["text"]
    store = await open_store()
    await handle_update(click, settings, store, bot)
    bot.delete_forum_topic.assert_awaited_once()
    assert not read(db_path, "SELECT * FROM missing_topics")
    bot.edit_forum_topic.side_effect = TelegramBadRequest(method=EDIT, message="Bad Request: TOPIC_ID_INVALID")
    now = int(time())
    monkeypatch.setattr(topic_titles, "time", lambda: now + 61)
    assert await topic_titles.sync_one(store.engine, -42, partial(edit_title, bot))
    assert read(db_path, "SELECT reason FROM missing_topics") == [("detected",)]


async def test_general_delete_validates_id_scope_and_expiry(store, settings, db_path, bot):
    seed_task(db_path, "DONE")
    for i, arg in enumerate(("0", "3 4", "-3", "9" * 42), 70):
        await general(bot, settings, store, i, "/delete " + arg)
        assert (await drain(bot, store))["text"].startswith("Usage:")
    await general(bot, settings, store, 76, "/delete 777")
    assert "No confirmed" in (await drain(bot, store))["text"]
    bot.edit_forum_topic.assert_not_awaited()
    bot.edit_forum_topic.side_effect = TelegramBadRequest(method=EDIT, message="Bad Request: TOPIC_DELETED")
    await general(bot, settings, store, 77, "/delete 3")
    key = (await drain(bot, store))["reply_markup"].inline_keyboard[0][0].callback_data
    assert await accept(settings, store, bot, key, 78, topic=None, message_id=799) == artifact_runs.UNAVAILABLE
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE artifact_prompts SET expires=unixepoch()-1")
    assert await accept(settings, store, bot, key, 79, topic=None) == artifact_runs.UNAVAILABLE
    assert not read(db_path, "SELECT * FROM artifact_jobs")
