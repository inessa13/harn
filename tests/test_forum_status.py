import asyncio
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import EditForumTopic
from sqlalchemy.exc import OperationalError

from harn import status, topic_titles
from harn.intake import IncomingMessage
from harn.telegram import deliver_one, edit_icon, edit_title, handle_update
from tests.fixtures import GIT_URLS, event


pytestmark = pytest.mark.asyncio


async def update_state(store, thread, state, failure=None):
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql(
            "UPDATE tasks SET state = ?, latest_failure = ? WHERE chat_id = -42 AND thread_id = ?",
            (state, failure, thread),
        )


async def sync_title(bot, store, settings):
    return await topic_titles.sync_one(store.engine, settings.chat_id, partial(edit_title, bot))


async def test_spec_title_and_forum_count_share_one_display_state(store, settings, bot):
    for topic, state, mode in ((10, "NEW", "DRAFT"), (11, "SPEC_DRAFTING", "DRAFT"),
                               (12, "RECORDING_SPEC", "DRAFT"), (13, "PREPARING", "EXPLORE"),
                               (14, "WAITING_APPROVAL", "DRAFT")):
        await store.register(IncomingMessage(topic, -42, topic, 7, ""), "Display state", GIT_URLS)
        async with store.engine.begin() as conn:
            await conn.exec_driver_sql("UPDATE tasks SET state=?,start_mode=? WHERE thread_id=?", (state, mode, topic))
    for _ in range(5):
        assert await sync_title(bot, store, settings)
    assert [call.kwargs["name"].split("]")[0] for call in bot.edit_forum_topic.await_args_list] == [
        "[Spec", "[Spec", "[Spec", "[ExpP", "[Appr",
    ]
    await update_state(store, 10, "PREPARING")
    assert not await sync_title(bot, store, settings)
    text = await status.forum_status(store.engine, store.health, -42)
    assert "In-progress tasks: 5" in text and "Spec: 3" in text and "Explore preparation: 1" in text
    assert not any(phase in text for phase in ("NEW", "PREPARING", "SPEC_DRAFTING", "RECORDING_SPEC"))


async def test_titles_follow_latest_task_state_and_member_name(settings, store, bot, open_store, catalog):
    await handle_update(event(10, None, forum_topic_created={"name": "Fix checkout", "icon_color": 0}), settings, store)
    await handle_update(event(11, None, forum_topic_created={"name": "Notes", "icon_color": 0}, thread_id=11),
                        settings, store)
    await store.register(IncomingMessage(12, -43, 12, 7, ""), "Different forum", GIT_URLS)
    assert not await sync_title(bot, store, settings)
    bot.edit_forum_topic.assert_not_awaited()

    await handle_update(event(13, "RePoS: api\nKeep CASE"), settings, store)
    task = await store.task(-42, 10)
    assert task.description == "Keep CASE"
    assert await sync_title(bot, store, settings)
    bot.edit_forum_topic.assert_awaited_once_with(chat_id=-42, message_thread_id=10,
                                                name=f"[NEW] #{task.id} · Fix checkout")

    await update_state(store, 10, "SPEC_DRAFTING")

    async def advance(**kwargs):
        await update_state(store, 10, "WAITING_APPROVAL")
        await handle_update(event(15, None, forum_topic_edited={"name": f"[NEW] #{task.id} · Checkout follow-up"}),
                            settings, store)

    bot.edit_forum_topic.side_effect = advance
    assert await sync_title(bot, store, settings)
    await store.engine.dispose()
    store = await open_store()
    bot.edit_forum_topic.side_effect = None
    await handle_update(event(16, None, forum_topic_edited={"name": "Bot rename"}, is_bot=True), settings, store)
    await handle_update(event(14, None, forum_topic_edited={"name": "Older manual edit"}), settings, store)
    assert await sync_title(bot, store, settings)
    assert bot.edit_forum_topic.await_args.kwargs["name"] == f"[Appr] #{task.id} · Checkout follow-up"
    assert not await sync_title(bot, store, settings)


async def test_existing_title_recovers_from_permission_error(settings, store, bot, catalog, monkeypatch):
    now = SimpleNamespace(value=100)
    monkeypatch.setattr(topic_titles, "time", lambda: now.value)
    await handle_update(event(1, "repos: api\nPrivate request"), settings, store)
    await update_state(store, 10, "DONE")
    method = EditForumTopic(chat_id=-42, message_thread_id=10)
    bot.edit_forum_topic.side_effect = TelegramForbiddenError(method=method, message="Permission denied")

    assert await sync_title(bot, store, settings)
    assert bot.edit_forum_topic.await_args.kwargs["name"] == "[DONE] #1 · Task"
    assert not await sync_title(bot, store, settings)
    text = await status.forum_status(store.engine, store.health, -42)
    assert "Topic title synchronization failures: 1" in text
    assert "Private request" not in text and "Permission denied" not in text
    assert (await store.task(-42, 10)).state == "DONE"

    now.value += 30
    bot.edit_forum_topic.side_effect = TelegramBadRequest(method=method, message="Bad Request: TOPIC_NOT_MODIFIED")
    assert await sync_title(bot, store, settings)
    assert not await sync_title(bot, store, settings)
    assert "Topic title synchronization failures" not in await status.forum_status(store.engine, store.health, -42)
    long_title = topic_titles.render("WAITING_APPROVAL", 1, "🌍" * 120)
    assert long_title.startswith("[Appr] #1 · ") and len(long_title.encode("utf-16-le")) <= 256


async def test_icons_retry_independently_and_follow_latest_state(settings, store, open_store, bot, catalog, monkeypatch):
    clock = SimpleNamespace(now=100)
    monkeypatch.setattr(topic_titles, "time", lambda: clock.now)
    bot.get_forum_topic_icon_stickers.return_value = [
        SimpleNamespace(emoji=emoji, custom_emoji_id=str(index))
        for index, emoji in enumerate(("⏳", "⚙️", "✅", "❌"), 1)
    ]
    await handle_update(event(10, None, forum_topic_created={"name": "Fix", "icon_color": 0,
                                                            "icon_custom_emoji_id": "99"}), settings, store)
    await handle_update(event(11, None, forum_topic_created={"name": "General", "icon_color": 0}, thread_id=1),
                        settings, store)
    await handle_update(event(12, None, forum_topic_created={"name": "Unregistered", "icon_color": 0}, thread_id=12),
                        settings, store)
    await handle_update(event(13), settings, store)
    bot.edit_forum_topic.side_effect = TelegramForbiddenError(method=EditForumTopic(chat_id=-42, message_thread_id=10),
                                                            message="Denied")
    assert await topic_titles.sync_icon(store.engine, -42, partial(edit_icon, bot, store))
    assert bot.edit_forum_topic.await_args.kwargs == {"chat_id": -42, "message_thread_id": 10, "icon_custom_emoji_id": "1"}
    assert not await topic_titles.sync_icon(store.engine, -42, partial(edit_icon, bot, store))
    bot.edit_forum_topic.side_effect = None
    assert await sync_title(bot, store, settings)
    assert bot.edit_forum_topic.await_args.kwargs["name"] == "[NEW] #1 · Fix"
    await update_state(store, 10, "FAILED")
    await update_state(store, 10, "DONE")
    await store.engine.dispose()
    store = await open_store()
    assert await topic_titles.sync_icon(store.engine, -42, partial(edit_icon, bot, store))
    assert bot.edit_forum_topic.await_args.kwargs == {"chat_id": -42, "message_thread_id": 10, "icon_custom_emoji_id": "3"}
    assert not await topic_titles.sync_icon(store.engine, -42, partial(edit_icon, bot, store))
    assert await sync_title(bot, store, settings)


async def test_upgrade_preserves_legacy_presentation_until_a_state_change(settings, store, open_store, bot, catalog):
    await handle_update(event(1), settings, store)
    await update_state(store, 10, "WAITING_APPROVAL")
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("DROP TRIGGER task_topic_presentation")
        for column in ("icon_state", "icon_next_at", "generation", "title_dirty", "short_label"):
            await conn.exec_driver_sql(f"ALTER TABLE topic_titles DROP COLUMN {column}")
        await conn.exec_driver_sql("""
            UPDATE topic_titles SET applied_state='WAITING_APPROVAL',base_title='Checkout' WHERE thread_id=10
        """)
    await store.engine.dispose()
    store = await open_store()
    assert not await sync_title(bot, store, settings)
    assert not await topic_titles.sync_icon(store.engine, -42, partial(edit_icon, bot, store))
    assert await topic_titles.sync_one(store.engine, -42, partial(edit_title, bot), task_id=1)
    assert bot.edit_forum_topic.await_args.kwargs["name"] == "[WAITING_APPROVAL] #1 · Checkout"
    await handle_update(event(12, None, forum_topic_edited={"name": "[Appr] #1 · Follow-up"}), settings, store)
    assert await sync_title(bot, store, settings)
    assert bot.edit_forum_topic.await_args.kwargs["name"] == "[WAITING_APPROVAL] #1 · Follow-up"
    await update_state(store, 10, "WAITING_CLARIFICATION")
    assert await sync_title(bot, store, settings)
    assert bot.edit_forum_topic.await_args.kwargs["name"] == "[Clar] #1 · Follow-up"
    bot.get_forum_topic_icon_stickers.return_value = []
    assert await topic_titles.sync_icon(store.engine, -42, partial(edit_icon, bot, store))
    await update_state(store, 10, "FAILED")
    assert await sync_title(bot, store, settings)
    assert bot.edit_forum_topic.await_args.kwargs["name"] == "[Fail] #1 · Follow-up"
    assert "WAITING_APPROVAL" in topic_titles.TITLE_STATES
    labels = list(topic_titles.TITLE_STATES.values())
    assert len(set(labels)) == len(labels) and all(3 <= len(label) <= 5 for label in labels)


async def test_general_status_counts_only_forum_tasks(settings, store, bot, catalog, monkeypatch):
    states = ["IMPLEMENTING", "IMPLEMENTING", "WAITING_APPROVAL", "DONE", "FAILED",
              "EXPLORE", "PRE_DRAFT_ASK", "LEAVING_CONVERSATION"]
    for thread, state in enumerate(states, start=10):
        await handle_update(event(thread, thread_id=thread), settings, store)
        await update_state(store, thread, state, '{"stage":"VERIFYING","reason":"private details"}')
    await store.register(IncomingMessage(70, -43, 12, 7, ""), "Different forum", GIT_URLS)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE tasks SET state = 'VERIFYING' WHERE chat_id = -43")
    catalog.reset_mock()
    catalog.side_effect = AssertionError("status must not read the catalog")
    await handle_update(event(71, "/status", thread_id=None, user_id=9), settings, store)
    assert not await store.was_processed(71)
    await handle_update(event(72, "/status@HarnBot", thread_id=None), settings, store, bot)
    assert await topic_titles.refresh_status(store, settings.chat_id, partial(edit_title, bot))
    while await deliver_one(bot, store):
        pass
    reply = bot.send_message.await_args.kwargs
    assert "message_thread_id" not in reply
    assert reply["text"].splitlines() == [
        "Orchestrator: Unknown", "In-progress tasks: 6", "EXPLORE: 1", "PRE_DRAFT_ASK: 1",
        "LEAVING_CONVERSATION: 1", "WAITING_APPROVAL: 1", "IMPLEMENTING: 2",
        "Problems:", "- Failed tasks: 1 (VERIFYING: 1)",
    ]
    catalog.assert_not_called()

    unavailable = Mock()
    unavailable.connect.side_effect = OperationalError(None, None, RuntimeError("private error"))
    monkeypatch.setattr(store.health, "summary", lambda: ("Healthy", []))
    text = await status.forum_status(unavailable, store.health, -42)
    assert text.startswith("Orchestrator: Unknown\nIn-progress tasks: unavailable")
    assert "private error" not in text


async def test_worker_health_reflects_idle_work_retry_and_recovery(monkeypatch, store):
    now = SimpleNamespace(value=100)
    monkeypatch.setattr(status, "monotonic", lambda: now.value)
    instructions = asyncio.Queue()
    observed = asyncio.Event()

    async def worker():
        while action := await instructions.get():
            action()
            observed.set()

    async def step(action):
        observed.clear()
        await instructions.put(action)
        await observed.wait()

    async with asyncio.TaskGroup() as group:
        store.health.track(group, "Verification", worker)
        assert store.health.summary() == ("Unknown", [])
        await step(status.checkpoint)
        assert store.health.summary() == ("Healthy", [])
        assert "In-progress tasks: 0\nProblems: none known" in await status.forum_status(store.engine, store.health, -42)
        await step(lambda: status.working(310))
        now.value += 300
        assert store.health.summary() == ("Healthy", [])
        now.value += 11
        assert store.health.summary() == ("Degraded", ["Verification stalled"])
        await step(status.checkpoint)
        await step(lambda: status.retrying(120))
        now.value += 100
        assert store.health.summary() == ("Unknown", [])
        await step(lambda: status.retrying(120))
        assert store.health.summary() == ("Degraded", ["Verification retrying after errors"])
        await step(status.checkpoint)
        assert store.health.summary() == ("Healthy", [])
        await instructions.put(None)
    assert store.health.summary() == ("Degraded", ["Verification stopped"])
