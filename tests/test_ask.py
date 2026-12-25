import asyncio
import json
import sqlite3
from time import time
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
import pytest_asyncio

from harn.draft_runs import ASK_PENDING, DraftQueue, session_rollout
from harn.drafting import adopt_review, codex_command, worker_mounts
from harn.interfaces import RunEvent
from harn.telegram import deliver_one, handle_update
from harn.turns import process_turn, question_snapshot
from tests.fixtures import approval_event, event, write_change
from tests.test_drafting import output
from tests.test_revisions import seed_completed


pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def reviewed(draft_meta, settings, store, db_path, tmp_path, bot):
    settings.workspace_root = tmp_path / "workspaces"
    task = settings.workspace_root / "2"
    change = write_change(task, 2)
    for directory in (".codex", "repos/api", "repos/ui"):
        (task / directory).mkdir(parents=True)
    seed_completed(db_path)
    thread = str(uuid4())
    folder = task / ".codex/sessions/2026/12/22"
    folder.mkdir(parents=True)
    (folder / f"rollout-test-{thread}.jsonl").touch()
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE draft_sessions SET thread_id = ?", (thread,))
        db.execute("UPDATE draft_runs SET thread_id = ? WHERE run_id = 'ready'", (thread,))
    await adopt_review(settings, DraftQueue(store.engine, settings))
    assert await deliver_one(bot, store)
    bot.send_message.return_value = event(801).message
    assert await deliver_one(bot, store)
    key = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][1].callback_data
    return thread, change, key


def topic(update_id, text, **kwargs):
    return event(update_id, text, thread_id=55, **kwargs)


async def drain(bot, store):
    bot.send_message.reset_mock()
    while await deliver_one(bot, store):
        pass
    return [call.kwargs["text"] for call in bot.send_message.await_args_list]


async def test_toggle_scope_and_text_routing(reviewed, settings, store, db_path, open_store, bot, catalog):
    for update in (event(23, "/ask", thread_id=1), event(24, "/ask"),
                   topic(25, "/ask", user_id=9), topic(26, "/ask", chat_id=-43),
                   topic(27, "/ask", is_bot=True)):
        await handle_update(update, settings, store)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE draft_sessions SET thread_id = NULL")
    await handle_update(topic(28, "/ask"), settings, store)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM topic_modes WHERE ask=1").fetchone() == (0,)
        db.execute("UPDATE draft_sessions SET thread_id = ?", (str(uuid4()),))
    await handle_update(topic(45, "/ask"), settings, store)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM topic_modes WHERE ask=1").fetchone() == (0,)
        db.execute("UPDATE draft_sessions SET thread_id = ?", (reviewed[0],))
    await handle_update(topic(29, "/notes"), settings, store)
    await handle_update(topic(30, "/ask"), settings, store)
    await handle_update(topic(31, "/notes"), settings, store)
    await handle_update(topic(32, "/ask"), settings, store)
    await store.engine.dispose()
    store = await open_store()
    await handle_update(topic(32, "/ask"), settings, store)
    await handle_update(topic(33, "/notes"), settings, store)
    await handle_update(topic(34, "/status"), settings, store)
    await handle_update(topic(35, "REPOS: API\nKeep registration"), settings, store)
    with patch.object(catalog, "return_value", {**catalog.return_value, "API": {}}):
        await handle_update(topic(46, "REPOS: API\nDo not change registration"), settings, store)
    await handle_update(topic(36, "   "), settings, store)
    await handle_update(topic(37, "Question in a different topic.", chat_id=-43), settings, store)
    question = topic(38, "Could this be narrower?", reply_to_message=event(801).message)
    await handle_update(question, settings, store)
    await handle_update(question, settings, store)
    await handle_update(topic(39, "/ask"), settings, store)
    await handle_update(topic(39, "/ask"), settings, store)
    texts = await drain(bot, store)
    assert "Turn off /notes before enabling /ask." in texts
    assert "Turn off /ask before enabling /notes." in texts
    assert any(text.startswith("Task #2 · WAITING_APPROVAL\nRevision v1:") for text in texts)
    assert "Task #2 registered." in texts
    assert any("Project alias 'API' is ambiguous" in text for text in texts)
    assert sum("Ask mode is on." in text for text in texts) == 1
    assert sum("Ask mode is off." in text for text in texts) == 1
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT ask, notes FROM topic_modes WHERE thread_id=55").fetchone() == (0, 0)
        assert db.execute("SELECT input, reply_to FROM draft_runs WHERE stage='ASK'").fetchall() == [
            ("Could this be narrower?", 38)]
        assert db.execute("SELECT description FROM tasks").fetchall() == [("Translate to OpenSpec",)]


async def test_questions_resume_in_order_and_deliver_saved_answers(reviewed, settings, store, open_store, bot):
    thread, change, _ = reviewed
    rollout = session_rollout(settings.workspace_root, 2, thread)
    started_at = int(time())

    def rollout_turn(tokens):
        payloads = [
            {"type": "task_started", "started_at": started_at},
            {"type": "token_count", "info": {"last_token_usage": {"total_tokens": tokens},
                                             "model_context_window": 1000}},
        ]
        with rollout.open("a", encoding="utf-8") as stream:
            for payload in payloads:
                stream.write(json.dumps({"type": "event_msg", "payload": payload}) + "\n")

    rollout_turn(900)
    expected = (change / "proposal.md").read_bytes()
    (change / "proposal.md").write_text("Different working copy")
    await handle_update(topic(40, "/ask"), settings, store)
    await handle_update(topic(41, "What does the proposal mean?"), settings, store)
    await handle_update(topic(42, "What did your first answer mean?"), settings, store)
    queue = DraftQueue(store.engine, settings)
    now = int(time())
    first = await queue.next_run(now, 600)
    assert first.asking and first.revision == 1 and first.resume_thread == thread
    runtime = Mock()
    runtime.observe.return_value = RunEvent("missing")
    await process_turn(queue, runtime, first, settings)
    runtime.create.assert_called_once_with(first)
    runtime.start.assert_called_once_with(first)
    command = codex_command(first)
    assert "resume" in command and command[-3] == thread
    assert '{"answer":"..."}' in command[-1] and first.input in command[-1]
    snapshot = question_snapshot(settings.workspace_root, first)
    assert (snapshot / "proposal.md").read_bytes() == expected
    mounts = {mount["Target"]: mount for mount in worker_mounts(settings, first)}
    assert mounts["/task/openspec/changes/task-2"]["Source"] == str(snapshot)
    assert {path for path, mount in mounts.items() if not mount["ReadOnly"]} == {"/task/.codex"}

    await store.engine.dispose()
    store = await open_store()
    queue = DraftQueue(store.engine, settings)
    resumed = await queue.next_run(now, 600)
    assert resumed.run_id == first.run_id and resumed.state == "launched"
    assert resumed.rollout_offset == rollout.stat().st_size
    rollout_turn(200)
    long_answer = "a" * 4095 + "🌍" + "b" * 4097
    runtime.observe.return_value = RunEvent("finished", output(thread, json.dumps({"answer": long_answer})))
    await process_turn(queue, runtime, resumed, settings)
    await process_turn(queue, runtime, resumed, settings)
    await store.engine.dispose()
    store = await open_store()
    queue = DraftQueue(store.engine, settings)
    await process_turn(queue, runtime, await queue.next_run(now, 600), settings)
    assert not snapshot.exists() and (change / "proposal.md").read_text() == "Different working copy"

    second = await queue.next_run(now, 600)
    assert second.input == "What did your first answer mean?" and second.resume_thread == thread
    runtime.observe.return_value = RunEvent("missing")
    await process_turn(queue, runtime, second, settings)
    runtime.observe.return_value = RunEvent("finished", output(thread, '{"answer":"Follow-up answer."}'))
    await process_turn(queue, runtime, await queue.next_run(now, 600), settings)
    await drain(bot, store)
    linked = [(call.kwargs["reply_parameters"].message_id, call.kwargs["text"])
              for call in bot.send_message.await_args_list if "reply_parameters" in call.kwargs]
    assert len(linked) == 4 and linked[-1] == (42, "Follow-up answer.\n\nContext window occupancy: unavailable.")
    assert all(message_id == 41 for message_id, _ in linked[:-1])
    assert "".join(text for _, text in linked[:-1]) == long_answer + "\n\nContext window occupied: 20%."
    assert all(len(text.encode("utf-16-le")) <= 8192 for _, text in linked)
    task = await store.task(-42, 55)
    assert task.state == "WAITING_APPROVAL" and task.card_sent and task.revision == 1

    await handle_update(topic(43, "/ask"), settings, store)
    await handle_update(topic(44, "Change: revise the proposal"), settings, store)
    await process_turn(queue, runtime, await queue.next_run(now, 600), settings)
    revision = await queue.next_run(now, 600)
    assert revision.stage == "SPEC_DRAFTING" and revision.resume_thread == thread
    assert revision.input == "Change: revise the proposal"


async def test_pending_question_blocks_review_actions_until_failure(reviewed, settings, store, bot, db_path):
    thread, _, key = reviewed
    await handle_update(topic(50, "/ask"), settings, store)
    await handle_update(topic(51, "Will this affect existing tasks?"), settings, store)
    await handle_update(topic(52, "/ask"), settings, store)
    await asyncio.gather(
        handle_update(approval_event(53, key), settings, store, bot),
        handle_update(topic(54, "Please edit the spec"), settings, store),
    )
    assert bot.answer_callback_query.await_args.kwargs["text"] == ASK_PENDING
    await handle_update(approval_event(55, key.replace("approve:", "read:")), settings, store, bot)
    assert bot.answer_callback_query.await_args.kwargs["text"] is None
    await handle_update(topic(56, "/delete"), settings, store)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM draft_approvals").fetchone() == (0,)
        assert db.execute("SELECT COUNT(*) FROM draft_events WHERE kind='retire_card'").fetchone() == (0,)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 600)
    runtime = Mock()
    runtime.observe.return_value = RunEvent("finished", output(thread, '{"summary":"Wrong result contract"}'))
    await process_turn(queue, runtime, run, settings)
    texts = await drain(bot, store)
    assert texts.count(ASK_PENDING) == 2
    assert any(text.startswith(ASK_PENDING) and "Use /decline" in text for text in texts)
    assert any("did not return a valid answer" in text and "Resend" in text for text in texts)
    failure = next(index for index, text in enumerate(texts) if "Question failed" in text)
    assert texts[failure].endswith("\n\nContext window occupancy: unavailable.")
    assert (await store.task(-42, 55)).state == "WAITING_APPROVAL"
    await handle_update(approval_event(53, key), settings, store, bot)
    assert (await store.task(-42, 55)).state == "WAITING_APPROVAL"
    await handle_update(topic(57, "/ask"), settings, store)
    await handle_update(approval_event(58, key), settings, store, bot)
    assert (await store.task(-42, 55)).state == "RECORDING_SPEC"
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT ask FROM topic_modes WHERE thread_id=55").fetchone() == (0,)


@pytest.mark.parametrize("unavailable", ["review", "conversation"])
async def test_unavailable_question_is_not_launched(reviewed, settings, store, db_path, bot, unavailable):
    await handle_update(topic(60, "/ask"), settings, store)
    await handle_update(topic(61, "Is this still current?"), settings, store)
    if unavailable == "review":
        with sqlite3.connect(db_path) as db:
            db.execute("UPDATE tasks SET state='SPEC_DRAFTING'")
        expected_state = "SPEC_DRAFTING"
        expected_error = "review or conversation is no longer available"
    else:
        (settings.workspace_root / "2/.codex/sessions/2026/12/22" / f"rollout-test-{reviewed[0]}.jsonl").unlink()
        expected_state = "WAITING_APPROVAL"
        expected_error = "saved conversation could not be resumed"
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 600)
    runtime = Mock()
    runtime.observe.return_value = RunEvent("missing")
    await process_turn(queue, runtime, run, settings)
    runtime.create.assert_not_called()
    runtime.start.assert_not_called()
    assert any(expected_error in text for text in await drain(bot, store))
    assert (await store.task(-42, 55)).state == expected_state


async def test_question_and_approval_cannot_both_be_accepted(reviewed, settings, store, bot, db_path):
    _, _, key = reviewed
    await handle_update(topic(70, "/ask"), settings, store)
    await asyncio.gather(
        handle_update(topic(71, "Can this be approved?"), settings, store),
        handle_update(approval_event(72, key), settings, store, bot),
    )
    with sqlite3.connect(db_path) as db:
        approved = db.execute("SELECT COUNT(*) FROM draft_approvals").fetchone()[0]
        questions = db.execute("SELECT COUNT(*) FROM draft_runs WHERE stage='ASK'").fetchone()[0]
        assert (approved, questions) in {(0, 1), (1, 0)}
