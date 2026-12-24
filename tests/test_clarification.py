import asyncio
import sqlite3
from time import time
from uuid import uuid4

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage

from harn.commands import task_details
from harn.draft_runs import DraftQueue
from harn.telegram import deliver_one
from tests.fixtures import event
from tests.fixtures import handle_draft_update as handle_update


pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("catalog")]


async def test_question_delivery_resume_and_retry(settings, store, bot, open_store, db_path):
    settings.allowed_user_ids = frozenset({7, 8})
    await handle_update(event(1), settings, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 600)
    await queue.launched(run)
    thread = str(uuid4())
    await queue.thread(run, thread)
    questions = {"questions": ["Which branch?", "Which target?"]}
    await queue.finish(run, result=questions)
    await queue.finish(run, result=questions)
    await queue.cleaned(run)
    await store.engine.dispose()
    store = await open_store()
    assert "waiting for delivery" in task_details(await store.task(-42, 10))
    for _ in range(2):
        await deliver_one(bot, store)
    bot.send_message.side_effect = TelegramNetworkError(SendMessage(chat_id=-42, text=""), "offline")
    await deliver_one(bot, store)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT message_id, next_attempt_at FROM draft_events").fetchone()[0] is None
        db.execute("UPDATE draft_events SET next_attempt_at = 0")
    bot.send_message.side_effect = None
    await deliver_one(bot, store)
    sent = bot.send_message.await_args.kwargs["text"]
    assert sent.startswith("Which branch?\nWhich target?\n")
    assert f"answer {run.run_id[:12]}: <text>" in sent
    assert sent.endswith("\n\nContext window occupancy: unavailable.")
    assert "Answer the current question" in task_details(await store.task(-42, 10))
    await handle_update(event(1100, "/notes"), settings, store)
    await handle_update(event(1101, "Notes are not an answer", reply_to_message=event(800).message), settings, store)
    assert (await store.task(-42, 10)).state == "WAITING_CLARIFICATION"
    await handle_update(event(1102, "/notes"), settings, store)

    await handle_update(event(3, thread_id=11), settings, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    other = await queue.next_run(int(time()), 600)
    assert other.task_id == 2
    await queue.finish(other, error="Could not launch.")
    await queue.cleaned(other)
    prompt = event(800).message
    for update in (event(4, "no", user_id=9, reply_to_message=prompt),
                   event(5, "no", thread_id=11, reply_to_message=prompt),
                   event(6, "no", reply_to_message=event(799).message)):
        await handle_update(update, settings, store)
    assert (await store.task(-42, 10)).state == "WAITING_CLARIFICATION"
    answers = [event(i, f"Choice: {i}", user_id=8) for i in (7, 8)]
    await asyncio.gather(*(handle_update(update, settings, store) for update in answers))
    for update in answers:
        await handle_update(update, settings, store)
    continued = await queue.next_run(int(time()), 600)
    assert continued.resume_thread == thread and continued.input in {"Choice: 7", "Choice: 8"}
    await queue.launched(continued)
    await queue.finish(continued, error="Codex exited with code 1.")
    await queue.cleaned(continued)
    await handle_update(event(9, "/retry"), settings, store)
    retry = await queue.next_run(int(time()), 600)
    assert (retry.input, retry.resume_thread) == (continued.input, thread)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM draft_runs WHERE task_id=1").fetchone() == (3,)
        assert db.execute("SELECT source_run,member_update,member_user FROM draft_runs WHERE run_id=?",
                          (continued.run_id,)).fetchone() == (run.run_id, int(continued.input[-1]), 8)


async def test_upgrade_questions_and_pending_handoff(store, open_store, settings, db_path):
    for number in (1, 2):
        await handle_update(event(number, thread_id=number + 10), settings, store)
        await store.finish_preparation(await store.claim_preparation(), None)
    with sqlite3.connect(db_path) as db:
        db.execute("DELETE FROM draft_runs WHERE task_id=2")
        db.execute("DELETE FROM draft_sessions WHERE task_id=2")
        db.execute("""UPDATE draft_runs SET state='completed', cleaned=1,
                      result='{"questions":["What scope?"]}', thread_id='saved'""")
        db.execute("UPDATE draft_sessions SET thread_id='saved'")
        db.execute("""UPDATE preparation_events SET reply =
                   'The workspace is ready. This version does not start specification drafting automatically.'""")
    for _ in range(2):
        await store.engine.dispose()
        store = await open_store()
    with sqlite3.connect(db_path) as db:
        [(prompt,)] = db.execute("SELECT reply FROM draft_events").fetchall()
        assert prompt.startswith("What scope?\n") and prompt.endswith("Context window occupancy: unavailable.")
        notices = db.execute("SELECT reply FROM preparation_events ORDER BY task_id").fetchall()
        assert "queued" in notices[0][0] and "/retry" in notices[1][0]
        assert db.execute("SELECT count(*) FROM draft_runs").fetchone() == (1,)
