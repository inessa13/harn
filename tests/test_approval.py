import asyncio
import sqlite3
from datetime import datetime
from time import time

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
    return sent["reply_markup"].inline_keyboard[0][1].callback_data, sent["text"].split("SHA-256: ")[1]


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
        [(task, rev, sha, actor, date)] = db.execute("SELECT * FROM draft_approvals").fetchall()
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
