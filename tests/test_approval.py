import asyncio
import sqlite3
from datetime import datetime
from time import time
from uuid import uuid4

import pytest
import pytest_asyncio
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import DeleteMessage
from sqlalchemy.exc import IntegrityError

from harn.draft_runs import DraftQueue
from harn.drafting import adopt_review
from harn.telegram import deliver_one, handle_update
from tests.fixtures import approval_event, event, write_change
from tests.test_revisions import seed_completed


pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def review(draft_meta, settings, store, db_path, tmp_path, bot):
    settings.workspace_root = tmp_path
    write_change(tmp_path / "2", 2)
    seed_completed(db_path)
    await adopt_review(settings, DraftQueue(store.engine, settings))
    assert await deliver_one(bot, store)
    bot.send_message.return_value = event(801).message
    assert await deliver_one(bot, store)
    sent = bot.send_message.await_args.kwargs
    with sqlite3.connect(db_path) as db:
        digest, = db.execute("SELECT sha256 FROM draft_revisions").fetchone()
    assert digest not in sent["text"]
    return sent["reply_markup"].inline_keyboard[0][1].callback_data, digest


async def test_reader_cancel_and_approval_cleanup(review, settings, store, bot, open_store):
    approve, _ = review
    read = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
    bot.send_message.return_value = event(802).message
    await handle_update(approval_event(10, read), settings, store, bot)
    await handle_update(approval_event(11, "reader:cancel", message_id=802, actor=99), settings, store, bot)
    assert not await deliver_one(bot, store)
    await handle_update(approval_event(12, "reader:cancel", message_id=802), settings, store, bot)
    assert await deliver_one(bot, store)
    bot.delete_message.assert_awaited_once_with(chat_id=-42, message_id=802)

    bot.send_message.return_value = event(803).message
    await handle_update(approval_event(13, read), settings, store, bot)
    await handle_update(approval_event(14, approve), settings, store, bot)
    await store.track_reader(2, -42, 55, 804, int(time()), 1)
    sent = bot.send_message.await_count
    await handle_update(approval_event(15, read), settings, store, bot)
    assert bot.send_message.await_count == sent
    bot.delete_message.side_effect = TelegramNetworkError(DeleteMessage(chat_id=-42, message_id=803), "offline")
    while await deliver_one(bot, store):
        pass
    bot.delete_message.side_effect = None
    store = await open_store()
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE revision_readers SET next_attempt_at=0 WHERE next_attempt_at IS NOT NULL")
    while await deliver_one(bot, store):
        pass
    assert {call.kwargs["message_id"] for call in bot.delete_message.await_args_list} == {802, 803, 804}
    bot.edit_message_reply_markup.assert_awaited_with(chat_id=-42, message_id=801, reply_markup=None)
    assert (await store.task(-42, 55)).state == "RECORDING_SPEC"


async def test_approval_authorization_and_atomic_commit(review, settings, store, db_path, bot, open_store):
    key, digest = review
    for args in ({"actor": 9}, {"is_bot": True}, {"message_id": 800}, {"topic": 1}, {"topic": 56}, {"chat": -99}):
        await handle_update(approval_event(10, key, **args), settings, store, bot)
    await handle_update(approval_event(11, "approve:wrong"), settings, store, bot)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE draft_revisions SET sha256='wrong'")
    await handle_update(approval_event(12, key), settings, store, bot)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM draft_approvals").fetchone() == (0,)
        db.execute("UPDATE draft_revisions SET sha256=?", (digest,))
        db.execute("""CREATE TRIGGER reject_approval BEFORE UPDATE OF state ON tasks
                      WHEN NEW.state='RECORDING_SPEC' BEGIN SELECT RAISE(ABORT,'rollback'); END""")
    approved = approval_event(20, key, actor=8)
    settings.allowed_user_ids = frozenset({7, 8})
    with pytest.raises(IntegrityError):
        await handle_update(approved, settings, store, bot)
    assert not await store.was_processed(20)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM draft_approvals").fetchone() == (0,)
        db.execute("DROP TRIGGER reject_approval")
    await handle_update(approved, settings, store, bot)
    await store.engine.dispose()
    store = await open_store()
    await handle_update(approved, settings, store, bot)
    await handle_update(approval_event(21, key), settings, store, bot)
    with sqlite3.connect(db_path) as db:
        [(task, rev, sha, actor, date)] = db.execute(
            "SELECT task_id,revision,sha256,user_id,approved_at FROM draft_approvals WHERE automation_id IS NULL"
        ).fetchall()
        assert (task, rev, sha, actor) == (2, 1, digest, 8) and datetime.fromisoformat(date)
        assert db.execute("SELECT state FROM tasks").fetchone() == ("RECORDING_SPEC",)
        assert db.execute("SELECT COUNT(*) FROM draft_runs").fetchone() == (2,)


async def test_approval_races_with_feedback(review, settings, store, db_path, bot):
    key, _ = review
    await asyncio.gather(
        handle_update(event(30, "Edit this", thread_id=55, reply_to_message=event(801).message), settings, store),
        handle_update(approval_event(31, key), settings, store, bot),
    )
    with sqlite3.connect(db_path) as db:
        approved = db.execute("SELECT COUNT(*) FROM draft_approvals").fetchone()[0]
        runs = db.execute("SELECT COUNT(*) FROM draft_runs WHERE state='queued'").fetchone()[0]
        assert (approved, runs) in {(0, 1), (1, 0)}
        assert db.execute("SELECT COUNT(*) FROM draft_events WHERE kind='retire_card'").fetchone() == (1,)
    await handle_update(approval_event(32, key), settings, store, bot)
    assert (await store.task(-42, 55)).state == ("RECORDING_SPEC" if approved else "SPEC_DRAFTING")


async def test_auto_approval_waits_for_review_question_and_recovers(review, settings, store, db_path, bot, open_store):
    key, digest = review
    thread = str(uuid4())
    folder = settings.workspace_root / "2/.codex/sessions/2026/12/25"
    folder.mkdir(parents=True)
    (folder / f"rollout-test-{thread}.jsonl").touch()
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE draft_sessions SET thread_id=?", (thread,))
        db.execute("UPDATE draft_runs SET thread_id=? WHERE run_id='ready'", (thread,))
    await store.check_auto_approvals(settings)
    assert (await store.task(-42, 55)).state == "WAITING_APPROVAL"
    await handle_update(event(40, "/ask", thread_id=55), settings, store)
    await handle_update(event(41, "What does this cover?", thread_id=55), settings, store)
    await handle_update(event(42, "/auto", thread_id=55), settings, store)
    await store.engine.dispose()
    store = await open_store()
    await store.check_auto_approvals(settings)
    assert (await store.task(-42, 55)).state == "WAITING_APPROVAL"
    queue = DraftQueue(store.engine, settings)
    turn = await queue.next_run(int(time()), 60)
    assert turn.asking
    await queue.finish(turn, result={"answer": "Only this service."})
    await queue.cleaned(turn)
    await asyncio.gather(store.check_auto_approvals(settings), store.check_auto_approvals(settings))
    await handle_update(approval_event(43, key), settings, store, bot)
    await store.engine.dispose()
    store = await open_store()
    await store.check_auto_approvals(settings)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT sha256,user_id FROM draft_approvals WHERE automation_id IS NOT NULL").fetchall() == [(digest, 7)]
        assert db.execute("SELECT count(*) FROM spec_recordings").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM draft_events WHERE kind='auto_approval'").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM processed_updates WHERE update_id=43").fetchone() == (0,)
    assert (await store.task(-42, 55)).state == "RECORDING_SPEC"


async def test_first_revision_auto_approves_before_card_delivery(draft_meta, settings, store, db_path, tmp_path, bot):
    settings.workspace_root = tmp_path
    write_change(tmp_path / "2", 2)
    seed_completed(db_path)
    await adopt_review(settings, DraftQueue(store.engine, settings))
    with sqlite3.connect(db_path) as db:
        revision, key = db.execute("SELECT revision,approval_key FROM draft_revisions").fetchone()
        assert revision == 1
        assert db.execute("SELECT message_id FROM draft_events WHERE kind='card'").fetchone() == (None,)
    await handle_update(approval_event(40, f"approve:{key}"), settings, store, bot)
    assert (await store.task(-42, 55)).state == "WAITING_APPROVAL"
    await handle_update(event(41, "/auto", thread_id=55), settings, store)
    await asyncio.gather(store.check_auto_approvals(settings), store.check_auto_approvals(settings))
    assert (await store.task(-42, 55)).state == "RECORDING_SPEC"
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT revision,g.user_id FROM draft_approvals a JOIN automation_grants g "
                          "ON a.automation_id=g.id").fetchall() == [(1, 7)]
        assert db.execute("SELECT count(*) FROM spec_recordings").fetchone() == (1,)
        assert db.execute("SELECT message_id FROM draft_events WHERE kind='card'").fetchone() == (None,)
    while await deliver_one(bot, store):
        pass
    assert any("Revision v1 approved automatically." in call.kwargs["text"] for call in bot.send_message.await_args_list)
    assert bot.edit_message_reply_markup.await_count == 1


@pytest.mark.parametrize("decision", ["approve", "edit", "off"])
async def test_manual_decision_wins_before_auto_approval(review, settings, store, db_path, bot, decision):
    key, _ = review
    await handle_update(event(40, "/auto", thread_id=55), settings, store)
    if decision == "approve":
        await handle_update(approval_event(41, key), settings, store, bot)
    else:
        text = "/auto" if decision == "off" else "Please edit this."
        await handle_update(event(41, text, thread_id=55), settings, store, bot)
    await store.check_auto_approvals(settings)
    with sqlite3.connect(db_path) as db:
        assert not db.execute("SELECT 1 FROM draft_approvals WHERE automation_id IS NOT NULL").fetchone()
    expected = {"approve": "RECORDING_SPEC", "edit": "SPEC_DRAFTING", "off": "WAITING_APPROVAL"}
    assert (await store.task(-42, 55)).state == expected[decision]
