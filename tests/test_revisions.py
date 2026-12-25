import hashlib
import json
import sqlite3
from io import BytesIO
from time import time
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage

from harn.cleanup import cleanup_one
from harn.commands import task_details
from harn.draft_runs import DraftQueue
from harn.drafting import adopt_review
from harn.revisions import RevisionError, binding, capture
from harn.review import reader
from harn.telegram import deliver_one, handle_update
from tests.fixtures import approval_event, event, write_change


def test_reader_files_preserves_origin_through_pagination():
    archive = BytesIO()
    with ZipFile(archive, "w") as snapshot:
        for index in range(8):
            snapshot.writestr(f"notes/{index}.md", "Note")
        snapshot.writestr("proposal.md", "A paragraph.\n\n" * 800)
    data = archive.getvalue()
    revision = SimpleNamespace(task_id=3, revision=1, archive=data, sha256=hashlib.sha256(data).hexdigest(),
                               approval_key="key", previous_key=None)

    def actions(index, page, compact=False):
        _, markup = reader(revision, index, page, compact=compact)
        return {button.text: button.callback_data for row in markup.inline_keyboard for button in row}

    assert actions(-2, 0)["Proposal"] == "view:key:8:0:c"
    assert actions(8, 0, compact=True)["Next"] == "view:key:8:1:c"
    assert actions(8, 1, compact=True)["Files"] == "view:key:-2:0"
    assert actions(-1, 1)["9. proposal.md"] == "view:key:8:0"
    assert actions(8, 1)["Files"] == "view:key:-1:1"


@pytest.mark.parametrize("problem", ["missing", "blank", "no-spec", "strict", "outside", "broken", "cycle", "non-utf8"])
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
    elif problem == "non-utf8":
        path = change / "binary.dat"
        path.write_bytes(b"\xff")
        with pytest.raises(RevisionError, match="binary.dat"):
            capture(tmp_path, 2)
        return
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
async def test_upgrade_and_review_redelivery(draft_meta, settings, store, open_store, db_path, tmp_path, bot):
    settings.workspace_root = tmp_path / "tasks"
    change = write_change(settings.workspace_root / "2", 2)
    original = "Привет 🌍 OpenSpec\n" * 400
    (change / "large.txt").write_text(original, encoding="utf-8")
    expected = {p.relative_to(change).as_posix(): p.read_bytes() for p in change.rglob("*") if p.is_file()}
    seed_completed(db_path)
    for _ in range(2):
        await store.engine.dispose()
        store = await open_store()
        queue = DraftQueue(store.engine, settings)
        await adopt_review(settings, queue)
        assert await queue.next_run(int(time()), 60) is None
    assert "waiting for delivery" in task_details(await store.task(-42, 55))
    await deliver_one(bot, store)
    assert "Ready to review" in bot.send_message.await_args.kwargs["text"]
    bot.send_message.side_effect = TelegramNetworkError(SendMessage(chat_id=-42, text="test"), "offline")
    with patch("harn.telegram.time", return_value=100):
        await deliver_one(bot, store)
        assert not await deliver_one(bot, store)
    (change / "tasks.md").write_text("Edited after validation")
    (change / "large.txt").unlink()
    await store.engine.dispose()
    store = await open_store()
    bot.send_message.side_effect = None
    bot.send_message.return_value = event(801).message
    await deliver_one(bot, store)
    sent = bot.send_message.await_args.kwargs
    read_v1, approve_v1 = sent["reply_markup"].inline_keyboard[0]
    with sqlite3.connect(db_path) as db:
        [(revision, data, digest)] = db.execute("SELECT revision, archive, sha256 FROM draft_revisions").fetchall()
        assert revision == 1 and hashlib.sha256(data).hexdigest() == digest
        assert db.execute("SELECT count(*) FROM draft_runs").fetchone() == (2,)
    with ZipFile(BytesIO(data)) as archive:
        assert {path: archive.read(path) for path in archive.namelist()} == expected
    assert sent["message_thread_id"] == 55 and "revision v1" in sent["text"] and digest not in sent["text"]
    assert approve_v1.text == "Approve v1"
    assert "Read v1" in task_details(await store.task(-42, 55))

    bot.send_message.reset_mock()
    for args in ({"actor": 9}, {"topic": 56}, {"chat": -99}, {"message_id": 800}):
        await handle_update(approval_event(11, read_v1.callback_data, **args), settings, store, bot)
    bot.send_message.assert_not_awaited()
    bot.send_message.return_value = event(802).message
    await handle_update(approval_event(12, read_v1.callback_data), settings, store, bot)
    listing = bot.send_message.await_args.kwargs
    assert listing["message_thread_id"] == 55
    shortcuts = {item.text: item for row in listing["reply_markup"].inline_keyboard for item in row}
    assert shortcuts.keys() == {"Proposal", "Design", "Tasks", "More", "Cancel"}
    for shortcut in ("Proposal", "Design", "Tasks"):
        await handle_update(approval_event(12, shortcuts[shortcut].callback_data, message_id=802), settings, store, bot)
        view = bot.edit_message_text.await_args.kwargs
        files, = [item for row in view["reply_markup"].inline_keyboard for item in row if item.text == "Files"]
        await handle_update(approval_event(12, files.callback_data, message_id=802), settings, store, bot)
        assert bot.edit_message_text.await_args.kwargs["reply_markup"] == listing["reply_markup"]
    await handle_update(approval_event(12, shortcuts["More"].callback_data, message_id=802), settings, store, bot)
    view = bot.edit_message_text.await_args.kwargs
    assert "specs/shared/spec-workflow/spec.md" in view["text"]
    large = next(item for row in view["reply_markup"].inline_keyboard for item in row if "large.txt" in item.text)
    bot.edit_message_text.reset_mock()
    await handle_update(approval_event(13, large.callback_data), settings, store, bot)
    await handle_update(approval_event(13, large.callback_data, message_id=802, actor=9), settings, store, bot)
    bot.edit_message_text.assert_not_awaited()
    pages = []
    selected = large
    while selected is not None:
        await handle_update(approval_event(14, selected.callback_data, message_id=802), settings, store, bot)
        view = bot.edit_message_text.await_args.kwargs
        assert view["message_id"] == 802
        assert len(view["text"].encode("utf-16-le")) <= 8192
        pages.append(view["text"].split("\n\n", 2)[2])
        selected = next((item for row in view["reply_markup"].inline_keyboard for item in row
                         if item.text == "Next"), None)
    assert len(pages) > 1 and "".join(pages) == original
    back = next(item for row in view["reply_markup"].inline_keyboard for item in row if item.text == "Files")
    await handle_update(approval_event(15, back.callback_data, message_id=802), settings, store, bot)
    view = bot.edit_message_text.await_args.kwargs
    tasks = next(item for row in view["reply_markup"].inline_keyboard for item in row if "tasks.md" in item.text)
    await handle_update(approval_event(16, tasks.callback_data, message_id=802), settings, store, bot)
    assert expected["tasks.md"].decode() in bot.edit_message_text.await_args.kwargs["text"]

    feedback = event(20, "Use the new rules", thread_id=55, reply_to_message=event(800).message)
    await handle_update(feedback, settings, store)
    await handle_update(feedback, settings, store)
    while await deliver_one(bot, store):
        pass
    queue = DraftQueue(store.engine, settings)
    new = await queue.next_run(int(time()), 100)
    assert new.resume_thread == "saved-thread" and new.input == "Use the new rules"
    summary = "Updated the rules " + "🌍" * 2030
    await queue.observe_context(new, 20)
    await queue.finish(new, result={"summary": summary}, snapshot=capture(settings.workspace_root, 2))
    await queue.cleaned(new)
    bot.send_message.reset_mock()
    bot.send_message.side_effect = [event(message_id).message for message_id in (849, 850, 851)]
    while await deliver_one(bot, store):
        pass
    bot.send_message.side_effect = None
    parts = [call.kwargs for call in bot.send_message.await_args_list]
    assert len(parts) == 3
    assert "".join(part["text"] for part in parts[:-1]) == f"Task #2 · revision v2\n{summary}\n\nContext window occupied: 20%."
    assert all(len(part["text"].encode("utf-16-le")) <= 8192 for part in parts)
    second_card = parts[-1]
    assert "SHA-256:" not in second_card["text"] and "Context window" not in second_card["text"]
    assert second_card["reply_markup"].inline_keyboard[0][1].text == "Approve v2"
    retired = bot.edit_message_reply_markup.await_args.kwargs
    assert retired["message_id"] == 801 and retired["reply_markup"].inline_keyboard == [[read_v1]]
    bot.send_message.return_value = event(852).message
    await handle_update(approval_event(22, read_v1.callback_data), settings, store, bot)
    assert "revision v1" in bot.send_message.await_args.kwargs["text"]

    await handle_update(event(21, "Stale", thread_id=55, reply_to_message=event(801).message), settings, store)
    assert (await store.task(-42, 55)).state == "WAITING_APPROVAL"
    assert await queue.next_run(int(time()), 100) is None
    while await deliver_one(bot, store):
        pass

    await handle_update(event(900, "/clearchat", thread_id=55), settings, store)
    bot.send_message.return_value = event(901).message
    await deliver_one(bot, store)
    confirm = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    await handle_update(approval_event(901, confirm.callback_data, message_id=901), settings, store, bot)
    while await cleanup_one(bot, store):
        pass
    assert "waiting for delivery" in task_details(await store.task(-42, 55))
    bot.send_message.return_value = event(905).message
    while await deliver_one(bot, store):
        pass
    assert "Read v2" in task_details(await store.task(-42, 55))
    approve_v2 = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][1]
    await handle_update(approval_event(23, approve_v2.callback_data, message_id=851), settings, store, bot)
    assert (await store.task(-42, 55)).state == "WAITING_APPROVAL"
    (change / "tasks.md").write_text("Another workspace edit")
    await handle_update(approval_event(24, approve_v2.callback_data, message_id=905), settings, store, bot)
    with sqlite3.connect(db_path) as db:
        approved_sha, stored_sha = db.execute("""
            SELECT a.sha256, v.sha256 FROM draft_approvals a JOIN draft_revisions v USING(task_id, revision)
        """).fetchone()
    assert approved_sha == stored_sha and approved_sha not in second_card["text"]


@pytest.mark.asyncio
async def test_legacy_invalid_artifacts_allow_repair(draft_meta, settings, store, db_path, tmp_path):
    settings.workspace_root = tmp_path
    seed_completed(db_path)
    queue = DraftQueue(store.engine, settings)
    await adopt_review(settings, queue)
    assert (await store.task(-42, 55)).state == "FAILED"
    assert (await store.next_reply(0)).source == "failure"
    await handle_update(event(4, "/retry", thread_id=55), settings, store)
    retry = await queue.next_run(int(time()), 60)
    assert retry.resume_thread == "saved-thread" and retry.input == "Translate to OpenSpec"


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered", [True, False])
async def test_upgrade_zip_delivery(settings, store, open_store, db_path, bot, delivered):
    seed_completed(db_path)
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("tasks.md", "Legacy tasks")
        archive.writestr("notes/binary", b"\xff")
    data = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    key = binding("ready", 2, digest)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE tasks SET state='WAITING_APPROVAL'")
        db.executemany("INSERT INTO draft_revisions VALUES (2, ?, ?, ?, ?, ?, ?)", [
            (1, "old", "Earlier", data, digest, binding("old", 1, digest)),
            (2, "ready", "Legacy review", data, digest, key),
        ])
        db.execute("INSERT INTO draft_approvals(task_id, revision, sha256, user_id) VALUES(2, 1, ?, 7)", (digest,))
        db.execute("INSERT INTO draft_events(id,run_id,kind,reply,message_id,next_attempt_at) "
                   "VALUES (1, 'ready', 'summary', 'Legacy review', 800, NULL)")
        db.execute("INSERT INTO draft_events(id,run_id,kind,reply,message_id,next_attempt_at) "
                   "VALUES (2, 'ready', 'snapshot', 'Legacy ZIP', ?, ?)",
                   (801, None) if delivered else (None, 0))

    for _ in range(2):
        await store.engine.dispose()
        store = await open_store()
        await handle_update(approval_event(30, "approve:" + key), settings, store, bot)
        assert await DraftQueue(store.engine, settings).next_run(int(time()), 60) is None
    bot.send_message.return_value = event(803).message
    while await deliver_one(bot, store):
        pass
    if delivered:
        bot.edit_message_reply_markup.assert_awaited_once_with(chat_id=-42, message_id=801, reply_markup=None)
    else:
        bot.edit_message_reply_markup.assert_not_awaited()
    bot.send_document.assert_not_awaited()
    card = bot.send_message.await_args.kwargs
    assert "revision v2" in card["text"] and digest not in card["text"] and "notes/binary" in card["text"]
    [[read_v2]] = card["reply_markup"].inline_keyboard
    await handle_update(approval_event(31, "approve:" + key, message_id=803), settings, store, bot)
    assert (await store.task(-42, 55)).state == "WAITING_APPROVAL"

    await store.engine.dispose()
    store = await open_store()
    assert not await deliver_one(bot, store)
    bot.send_message.return_value = event(804).message
    await handle_update(approval_event(32, read_v2.callback_data, message_id=803), settings, store, bot)
    listing = bot.send_message.await_args.kwargs
    more = next(item for row in listing["reply_markup"].inline_keyboard for item in row if item.text == "More")
    await handle_update(approval_event(32, more.callback_data, message_id=804), settings, store, bot)
    listing = bot.edit_message_text.await_args.kwargs
    assert "notes/binary (unreadable)" in listing["text"]
    previous = next(item for row in listing["reply_markup"].inline_keyboard for item in row
                    if item.text == "Previous revision")
    await handle_update(approval_event(33, previous.callback_data, message_id=804), settings, store, bot)
    assert "revision v1" in bot.edit_message_text.await_args.kwargs["text"]
    await handle_update(event(34, "Replace the binary file", thread_id=55, reply_to_message=event(803).message),
                        settings, store)
    continuation = await DraftQueue(store.engine, settings).next_run(int(time()), 60)
    assert continuation.resume_thread == "saved-thread" and continuation.input == "Replace the binary file"
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT revision, sha256 FROM draft_approvals").fetchall() == [(1, digest)]
        assert db.execute("SELECT COUNT(*) FROM draft_events WHERE kind='card'").fetchone() == (1,)
