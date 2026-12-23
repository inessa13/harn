import sqlite3
from time import time

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText
from pydantic import ValidationError

from harn.config import Settings
from harn.draft_runs import DraftQueue
from harn.drafting import codex_command
from harn.intake import IncomingMessage
from harn.storage import Store
from harn.telegram import deliver_one, handle_update
from tests.fixtures import approval_event, event


DEFAULT = "model-default"
ALTERNATE = "model-alternate"


@pytest.mark.parametrize("value", ['["other"]', '[]', 'null', '[broken', '["model-default", "model-default"]',
                                   '["model-default", ""]'])
def test_model_list_validation(monkeypatch, settings, value):
    monkeypatch.setenv("HARN_DRAFT_MODELS", value)
    fields = settings.model_dump(exclude={"draft_models", "draft_model"})
    with pytest.raises(ValidationError, match="draft_models|HARN_DRAFT_MODELS"):
        Settings(_env_file=None, draft_model=DEFAULT, **fields)


def test_optional_model_list(monkeypatch, settings):
    fields = settings.model_dump(exclude={"draft_models", "draft_model"})
    monkeypatch.setenv("HARN_DRAFT_MODELS", "")
    assert Settings(_env_file=None, draft_model=DEFAULT, **fields).available_models == (DEFAULT,)
    monkeypatch.setenv("HARN_DRAFT_MODELS", f'["{ALTERNATE}", "{DEFAULT}"]')
    assert Settings(_env_file=None, draft_model=DEFAULT, **fields).available_models == (ALTERNATE, DEFAULT)


@pytest.mark.asyncio
@pytest.mark.parametrize("choose_alternate", [False, True])
async def test_model_picker_confirms_selection_in_place(settings, store, bot, choose_alternate):
    alternate = "model-" + "a" * 194
    settings.draft_model = DEFAULT
    settings.draft_models = (DEFAULT, alternate)
    await handle_update(event(1, "/model", thread_id=None, is_topic=False), settings, store, bot)
    assert await deliver_one(bot, store)
    picker = bot.send_message.await_args.kwargs["reply_markup"]
    choice = picker.inline_keyboard[int(choose_alternate)][0]
    await handle_update(approval_event(2, choice.callback_data, message_id=800, topic=None), settings, store, bot)

    bot.edit_message_text.assert_awaited_once_with(
        chat_id=-42, message_id=800, text=f"Selected forum model: {choice.text}", reply_markup=None,
    )
    bot.answer_callback_query.assert_awaited_once()
    assert await store.forum_model(-42, settings) == choice.text
    assert not await deliver_one(bot, store)
    assert bot.send_message.await_count == 1

    await handle_update(event(3, "/model", thread_id=1), settings, store, bot)
    assert await deliver_one(bot, store)
    sent = bot.send_message.await_args.kwargs
    assert sent["text"] == f"Forum model: {choice.text}"
    assert sent["reply_markup"] == picker


@pytest.mark.asyncio
async def test_model_picker_edit_failure_keeps_saved_selection(settings, store, bot, caplog):
    settings.draft_model = DEFAULT
    settings.draft_models = (DEFAULT, ALTERNATE)
    await handle_update(event(1, "/model", thread_id=1), settings, store, bot)
    assert await deliver_one(bot, store)
    choice = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[1][0]
    bot.edit_message_text.side_effect = TelegramBadRequest(EditMessageText(text="test"), "Message not found")
    with caplog.at_level("INFO", logger="harn.telegram"):
        await handle_update(approval_event(2, choice.callback_data, message_id=800, topic=1), settings, store, bot)

    assert "Could not update model picker update_id=2 (TelegramBadRequest)" in caplog.text
    bot.answer_callback_query.assert_awaited_once_with("2", text=f"Forum model: {ALTERNATE}")
    assert not await deliver_one(bot, store)
    assert bot.send_message.await_count == 1
    await handle_update(event(3, "/model", thread_id=55), settings, store, bot)
    assert await deliver_one(bot, store)
    assert bot.send_message.await_args.kwargs == {
        "chat_id": -42, "message_thread_id": 55, "text": f"Forum model: {ALTERNATE}",
    }


@pytest.mark.asyncio
async def test_forum_model_and_run_reservation(settings, store, open_store, db_path, bot):
    settings.draft_model = DEFAULT
    settings.draft_models = (DEFAULT, ALTERNATE)
    await handle_update(event(1, "/model", thread_id=None, is_topic=False), settings, store, bot)
    await deliver_one(bot, store)
    sent = bot.send_message.await_args.kwargs
    assert sent["text"] == f"Forum model: {DEFAULT}" and "message_thread_id" not in sent
    [default], [alternate] = sent["reply_markup"].inline_keyboard
    first = approval_event(2, alternate.callback_data, topic=None)
    for args in ({"topic": 55}, {"topic": 1, "actor": 99}, {"topic": 1, "is_bot": True},
                 {"topic": 1, "chat": -99}):
        await handle_update(approval_event(2, alternate.callback_data, **args), settings, store, bot)
    assert not await store.was_processed(2)
    assert await store.forum_model(-42, settings) == DEFAULT
    bot.edit_message_text.assert_not_awaited()

    for update_id, topic in ((3, 55), (4, 56)):
        await store.register(event_message(update_id, topic), "Read projects", {"api": "github"})
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE tasks SET state='SPEC_DRAFTING'")
    for update_id, topic in ((5, 55), (6, 56)):
        await handle_update(event(update_id, "/retry", thread_id=topic), settings, store, bot)
    queue = DraftQueue(store.engine, settings)
    started = await queue.next_run(int(time()), 120)
    assert started.model == DEFAULT
    await queue.launched(started)

    await handle_update(first, settings, store, bot)
    await store.engine.dispose()
    store = await open_store()
    queue = DraftQueue(store.engine, settings)
    recovered = await queue.next_run(int(time()), 120)
    assert recovered.run_id == started.run_id and recovered.state == "launched" and recovered.model == DEFAULT
    assert DEFAULT in codex_command(recovered)
    assert f'model_providers.harn.http_headers.X-Harn-Task-Id="{recovered.task_id}"' in codex_command(recovered)
    assert await store.forum_model(-42, settings) == ALTERNATE
    await queue.thread(recovered, "thread-55")
    await queue.finish(recovered, result={"questions": ["Which branch?"]})
    await queue.cleaned(recovered)
    another = await queue.next_run(int(time()), 120)
    assert another.model == ALTERNATE and another.task_id != started.task_id
    await queue.finish(another, error="Worker failed.")
    await queue.cleaned(another)

    bot.send_message.return_value = event(810).message
    while (reply := await store.next_reply(int(time()))) and reply.source != "question":
        await deliver_one(bot, store)
    assert await deliver_one(bot, store)
    await handle_update(event(7, "Release", thread_id=55, reply_to_message=event(810).message),
                        settings, store, bot)
    continued = await queue.next_run(int(time()), 120)
    assert continued.resume_thread == "thread-55" and continued.model == ALTERNATE
    command = codex_command(continued)
    assert "resume" in command and command[command.index("-m") + 1] == ALTERNATE

    await handle_update(event(8, "/model", thread_id=55), settings, store, bot)
    while await deliver_one(bot, store):
        pass
    sent = next(call.kwargs for call in reversed(bot.send_message.await_args_list)
                if call.kwargs.get("text") == f"Forum model: {ALTERNATE}")
    assert sent == {"chat_id": -42, "message_thread_id": 55, "text": f"Forum model: {ALTERNATE}"}

    await handle_update(approval_event(9, default.callback_data, topic=1), settings, store, bot)
    edit_count = bot.edit_message_text.await_count
    await handle_update(first, settings, store, bot)
    assert bot.edit_message_text.await_count == edit_count
    assert await store.forum_model(-42, settings) == DEFAULT
    await handle_update(approval_event(10, alternate.callback_data, topic=1), settings, store, bot)
    settings.draft_models = None
    assert await store.forum_model(-42, settings) == DEFAULT
    edit_count = bot.edit_message_text.await_count
    await handle_update(approval_event(11, alternate.callback_data, topic=1), settings, store, bot)
    assert not await store.was_processed(11)
    assert bot.edit_message_text.await_count == edit_count
    assert (await queue.next_run(int(time()), 120)).model == ALTERNATE
    await queue.finish(continued, error="Worker failed.")
    await queue.cleaned(continued)
    await handle_update(event(12, "/retry", thread_id=55), settings, store, bot)
    retried = await queue.next_run(int(time()), 120)
    assert retried.run_id != continued.run_id
    assert (retried.model, retried.resume_thread, retried.input) == (DEFAULT, "thread-55", "Release")
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT model FROM draft_runs ORDER BY rowid").fetchall() == [
            (DEFAULT,), (ALTERNATE,), (ALTERNATE,), (DEFAULT,),
        ]


def event_message(update_id, topic):
    return IncomingMessage(update_id, -42, topic, 7, "Read projects")


@pytest.mark.asyncio
async def test_legacy_reservation_keeps_default_at_upgrade(settings, store, db_path):
    await store.register(event_message(1, 55), "Read projects", {"api": "github"})
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE tasks SET state='SPEC_DRAFTING'")
    await handle_update(event(2, "/retry", thread_id=55), settings, store)
    first = await DraftQueue(store.engine, settings).next_run(int(time()), 120)
    await store.engine.dispose()
    with sqlite3.connect(db_path) as db:
        db.execute("ALTER TABLE draft_runs DROP COLUMN model")
    for legacy_model in (DEFAULT, ALTERNATE):
        reopened = await Store.open(db_path, legacy_model=legacy_model)
        try:
            settings.draft_model = legacy_model
            run = await DraftQueue(reopened.engine, settings).next_run(int(time()), 120)
            assert run.run_id == first.run_id and run.model == DEFAULT
        finally:
            await reopened.engine.dispose()
