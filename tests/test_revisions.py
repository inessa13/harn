import hashlib
import json
import sqlite3
from io import BytesIO
from time import time
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendDocument

from harn.cleanup import cleanup_one
from harn.commands import task_details
from harn.draft_runs import DraftQueue
from harn.drafting import adopt_review
from harn.revisions import RevisionError, capture
from harn.telegram import deliver_one, handle_update
from tests.fixtures import event, write_change


@pytest.mark.parametrize("problem", ["missing", "blank", "no-spec", "strict", "outside", "broken", "cycle"])
def test_capture_rejects_invalid_draft(tmp_path, problem):
    change = write_change(tmp_path / "2", 2)
    spec = change / "specs/shared/spec-workflow/spec.md"
    if problem == "missing":
        (change / "design.md").unlink()
    elif problem == "blank":
        (change / "tasks.md").write_bytes(b" ")
    elif problem == "no-spec":
        spec.unlink()
    elif problem == "strict":
        spec.write_text("Not a specification.")
    elif problem == "cycle":
        (change / "cycle").symlink_to(change)
    else:
        target = tmp_path / "private"
        if problem == "outside":
            target.write_text("private")
        (change / "link").symlink_to(target)
    with pytest.raises(RevisionError):
        capture(tmp_path, 2)


def seed_completed(path):
    description = "Translate to OpenSpec"
    with sqlite3.connect(path) as db:
        db.execute("""INSERT INTO tasks(id,chat_id,thread_id,user_id,state,description,projects)
                      VALUES(2,-42,55,7,'SPEC_DRAFTING',?,'{"api":"github","ui":"bitbucket"}')""", (description,))
        db.execute("INSERT INTO draft_sessions VALUES(2, 'saved-thread')")
        db.executemany("""INSERT INTO draft_runs(run_id,task_id,input,state,thread_id,result,error,cleaned)
                          VALUES(?,2,?,?,?,?,?,1)""", [
            ("old", description, "failed", None, None, "Missing image or network"),
            ("ready", description, "completed", "saved-thread", json.dumps({"summary": "Ready to review"}), None),
        ])


@pytest.mark.asyncio
async def test_upgrade_and_review_redelivery(settings, store, open_store, db_path, tmp_path, bot):
    settings.workspace_root = tmp_path / "tasks"
    change = write_change(settings.workspace_root / "2", 2)
    (change / "large.txt").write_bytes(b"OpenSpec\n" * 4000)
    expected = {p.relative_to(change).as_posix(): p.read_bytes() for p in change.rglob("*") if p.is_file()}
    seed_completed(db_path)
    for _ in range(2):
        await store.engine.dispose()
        store = await open_store()
        queue = DraftQueue(store.engine)
        await adopt_review(settings, queue)
        assert await queue.next_run(int(time()), 60) is None
    assert "waiting for delivery" in task_details(await store.task(-42, 55))
    await deliver_one(bot, store)
    assert "Ready to review" in bot.send_message.await_args.kwargs["text"]
    bot.send_document.side_effect = TelegramNetworkError(SendDocument(chat_id=-42, document="test"), "offline")
    with patch("harn.telegram.time", return_value=100):
        await deliver_one(bot, store)
        assert not await deliver_one(bot, store)
    (change / "tasks.md").write_text("Edited after validation")
    await store.engine.dispose()
    store = await open_store()
    bot.send_document.side_effect = None
    await deliver_one(bot, store)
    sent = bot.send_document.await_args.kwargs
    data = sent["document"].data
    digest = hashlib.sha256(data).hexdigest()
    with ZipFile(BytesIO(data)) as archive:
        assert {path: archive.read(path) for path in archive.namelist()} == expected
    assert sent["message_thread_id"] == 55 and digest in sent["caption"]
    assert sent["reply_markup"].inline_keyboard[0][0].text == "Approve v1"
    assert "Approve v1" in task_details(await store.task(-42, 55))
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT revision, archive, sha256 FROM draft_revisions").fetchall() == [(1, data, digest)]
        assert db.execute("SELECT count(*) FROM draft_runs").fetchone() == (2,)

    feedback = event(20, "Use the new rules", thread_id=55, reply_to_message=event(801).message)
    await handle_update(feedback, settings, store)
    await handle_update(feedback, settings, store)
    queue = DraftQueue(store.engine)
    new = await queue.next_run(int(time()), 100)
    assert new.resume_thread == "saved-thread" and new.input == "Use the new rules"
    await queue.finish(new, result={"summary": "Updated the rules"}, snapshot=capture(settings.workspace_root, 2))
    await queue.cleaned(new)
    bot.send_message.return_value = event(850).message
    bot.send_document.return_value = event(851).message
    while await deliver_one(bot, store):
        pass
    assert "Updated the rules" in bot.send_message.await_args.kwargs["text"]
    assert bot.send_document.await_args.kwargs["reply_markup"].inline_keyboard[0][0].text == "Approve v2"
    bot.edit_message_reply_markup.assert_awaited_once_with(chat_id=-42, message_id=801, reply_markup=None)
    await handle_update(event(21, "Stale", thread_id=55, reply_to_message=event(801).message), settings, store)
    assert (await store.task(-42, 55)).state == "WAITING_APPROVAL"
    assert await queue.next_run(int(time()), 100) is None

    await handle_update(event(900, "/clearchat", thread_id=55), settings, store)
    while await cleanup_one(bot, store):
        pass
    assert "waiting for delivery" in task_details(await store.task(-42, 55))
    bot.send_document.return_value = event(905).message
    while await deliver_one(bot, store):
        pass
    assert "Approve v2" in task_details(await store.task(-42, 55))


@pytest.mark.asyncio
async def test_legacy_invalid_artifacts_allow_repair(settings, store, db_path, tmp_path):
    settings.workspace_root = tmp_path
    seed_completed(db_path)
    queue = DraftQueue(store.engine)
    await adopt_review(settings, queue)
    assert (await store.task(-42, 55)).state == "FAILED"
    assert (await store.next_reply(0)).source == "failure"
    await handle_update(event(4, "/retry", thread_id=55), settings, store)
    retry = await queue.next_run(int(time()), 60)
    assert retry.resume_thread == "saved-thread" and retry.input == "Translate to OpenSpec"
