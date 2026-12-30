import asyncio
import json
import sqlite3
from time import time
from unittest.mock import Mock
from uuid import uuid4

import pytest

from harn import start_modes
from harn.draft_runs import DraftQueue
from harn.drafting import codex_command, worker_mounts
from harn.interfaces import RunEvent
from harn.preparation import prepare_one
from harn.telegram import deliver_one, handle_update
from harn.turns import process_turn
from tests.fixtures import approval_event, event, release_event, write_change
from tests.test_drafting import output
from tests.test_preparation import commit, projects


pytestmark = pytest.mark.asyncio


def buttons(bot):
    args = bot.send_message.await_args.kwargs
    return {button.text: button.callback_data for row in args["reply_markup"].inline_keyboard for button in row}


async def pick(bot, store, settings, update_id, key, **kwargs):
    await handle_update(approval_event(update_id, key, topic=kwargs.pop("topic", 10), **kwargs), settings, store, bot)


async def deliver_all(bot, store):
    while await deliver_one(bot, store):
        pass


async def test_registration_chooser_is_durable_and_selection_is_atomic(settings, store, open_store, bot, catalog):
    await handle_update(event(1), settings, store)
    await deliver_all(bot, store)
    keys = buttons(bot)
    assert tuple(keys) == ("Explore", "Ask")
    bypass = keys["Ask"].rsplit(":", 1)[0] + ":DRAFT"
    await pick(bot, store, settings, 11, bypass)
    for number, where in enumerate(({"actor": 8}, {"topic": 11}, {"chat": -9}, {"is_bot": True}), 2):
        await pick(bot, store, settings, number, keys["Ask"], **where)
    await handle_update(event(6, "/retry"), settings, store)
    await store.engine.dispose()
    store = await open_store()
    assert await store.claim_preparation() is None
    assert await DraftQueue(store.engine, settings).next_run(int(time()), 60) is None
    await handle_update(event(7, "repos: ui\nDo not replace this task"), settings, store)
    await deliver_all(bot, store)
    assert buttons(bot) == keys and list((await store.task(-42, 10)).projects) == ["api"]
    await asyncio.gather(pick(bot, store, settings, 8, keys["Explore"]),
                         pick(bot, store, settings, 9, keys["Ask"]))
    job = await store.claim_preparation()
    assert job.mode in start_modes.CONVERSATIONS
    await pick(bot, store, settings, 10, bypass)
    await store.finish_preparation(job, None)
    await store.finish_preparation(job, None)
    with sqlite3.connect(settings.database_path) as db:
        assert db.execute("SELECT stage FROM draft_runs").fetchall() == [(job.mode,)]
        assert db.execute("SELECT count(*) FROM preparation_events").fetchone() == (1,)


@pytest.mark.parametrize("mode", ["Explore", "Ask"])
async def test_read_only_conversation_exits_and_drafts_on_the_same_thread(draft_meta, mode, settings, store, open_store, bot, projects, tmp_path):
    del projects["api"]["verification_image"], projects["api"]["verification_command"]
    await handle_update(event(1, "all: Sample request"), settings, store)
    projects["later"] = {"url": "https://github.com/example/later"}
    await deliver_all(bot, store)
    initial = buttons(bot)
    await pick(bot, store, settings, 2, initial[mode])
    assert await prepare_one(settings, store)
    root = settings.workspace_root / "1"
    base = (await store.project_bases(1))["api"]
    assert base.verification_command == "" and not (root / "openspec").exists()
    queue = DraftQueue(store.engine, settings)
    first = await queue.next_run(int(time()), 60)
    assert first.stage == {"Explore": start_modes.EXPLORE, "Ask": start_modes.ASK}[mode]
    assert first.resume_thread is None and first.input == "Sample request" and first.revision is None
    mounts = {mount["Target"]: mount["ReadOnly"] for mount in worker_mounts(settings, first)}
    assert mounts == {"/task/.codex": False, "/task/repos/api": True, "/task/repos/ui": True}
    command = codex_command(first)
    assert "Do not edit files" in command[-1]
    assert 'model_providers.harn.http_headers.X-Harn-Task-Id="1"' in command

    thread = str(uuid4())
    revision_free_result = {"questions": ["Which project?", "What outcome?"]} if mode == "Explore" else {"answer": "First answer"}
    runtime = Mock()
    runtime.observe.return_value = RunEvent("finished", output=output(thread, json.dumps(revision_free_result)))
    await process_turn(queue, runtime, first, settings)
    await queue.cleaned(first)
    assert (await store.task(-42, 10)).revision is None
    await deliver_all(bot, store)
    reply = bot.send_message.await_args.kwargs
    assert reply["text"].endswith("\n\nContext window occupancy: unavailable.")
    if mode == "Explore":
        assert "Which project?\n2. What outcome?" in reply["text"]
    else:
        assert reply["text"].startswith("First answer\n")
    assert "Auto" not in buttons(bot)
    shortcut = reply["reply_markup"].inline_keyboard[0][0].callback_data

    await handle_update(event(3, "/notes"), settings, store)
    assert not await store.notes_mode(-42, 10)
    await handle_update(event(30, "RePoS: api\nKeep the original task"), settings, store)
    await handle_update(event(4, "Decision: no Telegram Reply needed"), settings, store)
    await handle_update(event(5, "Optional reply", reply_to_message=event(800).message), settings, store)
    followup = await queue.next_run(int(time()), 60)
    assert followup.resume_thread == thread and followup.input == "Decision: no Telegram Reply needed"
    sessions = root / ".codex/sessions/2026/12/22"
    sessions.mkdir(parents=True)
    rollout = sessions / f"rollout-test-{thread}.jsonl"
    rollout.write_text('{"type":"event_msg","payload":{"type":"task_started"}}\n')
    runtime.observe.return_value = RunEvent("missing")
    await process_turn(queue, runtime, followup, settings)
    runtime.start.assert_called_once_with(followup)
    await pick(bot, store, settings, 6, shortcut)
    await handle_update(event(7, "/ask"), settings, store)
    await handle_update(event(8, "Do not queue this during exit"), settings, store)
    await store.engine.dispose()
    store = await open_store()
    queue = DraftQueue(store.engine, settings)
    assert (await store.task(-42, 10)).state == start_modes.LEAVING
    await handle_update(event(7, "/ask"), settings, store)
    resumed = await queue.next_run(int(time()), 60)
    assert resumed.run_id == followup.run_id and resumed.state == "launched"
    assert resumed.resume_thread == thread and resumed.rollout_offset == rollout.stat().st_size
    with rollout.open("a") as stream:
        stream.write('{"type":"event_msg","payload":{"type":"task_started"}}\n')
        stream.write('{"type":"event_msg","payload":{"type":"token_count","info":'
                     '{"last_token_usage":{"total_tokens":320},"model_context_window":1000}}}\n')
    runtime.observe.return_value = RunEvent("finished", output=output(thread, '{"answer":"Follow-up answered"}'))
    await process_turn(queue, runtime, resumed, settings)
    await process_turn(queue, runtime, resumed, settings)
    await queue.cleaned(followup)
    last = await queue.next_run(int(time()), 60)
    assert last.input == "Optional reply" and last.resume_thread == thread
    await queue.finish(last, result={"answer": "Last answer"})
    await queue.cleaned(last)
    assert await queue.next_run(int(time()), 60) is None
    await deliver_all(bot, store)
    texts = [call.kwargs["text"] for call in bot.send_message.await_args_list]
    measured = "Follow-up answered\n\nContext window occupied: 32%."
    assert texts.count(measured) == 1
    assert texts.index(measured) < texts.index("Last answer\n\nContext window occupancy: unavailable.")
    fresh = buttons(bot)
    assert fresh.keys() == initial.keys() and fresh != initial
    assert (await store.task(-42, 10)).start_mode == start_modes.CHOICE
    await pick(bot, store, settings, 9, initial["Explore"])
    assert await store.claim_preparation() is None
    await pick(bot, store, settings, 12, fresh[mode])
    if mode == "Ask":
        assert await queue.next_run(int(time()), 60) is None
        await handle_update(event(13, "One more question"), settings, store)
    handoff = await queue.next_run(int(time()), 60)
    assert handoff.resume_thread == thread
    await queue.finish(handoff, result={"answer": "Ready to draft."})
    await queue.cleaned(handoff)
    await deliver_all(bot, store)
    fresh = buttons(bot)

    assert commit(tmp_path / "api", "advance") != base.sha
    projects["api"]["target_branch"] = "trunk"
    await pick(bot, store, settings, 10, fresh["Draft specification"])
    assert await prepare_one(settings, store)
    assert (await store.task(-42, 10)).state == "FAILED"
    assert (await store.task(-42, 10)).failure.project == "api"
    projects["api"].update(verification_image="python:3.12", verification_command="pytest -q")
    await handle_update(event(11, "/retry"), settings, store)
    assert await prepare_one(settings, store)
    draft = await queue.next_run(int(time()), 60)
    assert (draft.stage, draft.resume_thread, draft.input) == ("SPEC_DRAFTING", thread, "Sample request")
    assert (root / "openspec/changes/task-1/.openspec.yaml").is_file()
    pinned = (await store.project_bases(1))["api"]
    assert (pinned.branch, pinned.sha, pinned.verification_command) == (base.branch, base.sha, "pytest -q")
    if mode == "Ask":
        write_change(root, 1)
        runtime.observe.return_value = RunEvent("finished", output=output(thread, '{"summary":"Ready"}'))
        await process_turn(queue, runtime, draft, settings)
        task = await store.task(-42, 10)
        assert (task.state, task.revision) == ("WAITING_APPROVAL", 1)
    else:
        await queue.finish(draft, result={"questions": ["One last drafting question?"]})
        assert (await store.task(-42, 10)).state == "WAITING_CLARIFICATION"


async def test_explore_without_questions_keeps_chat_open_and_offers_draft(settings, store, bot, catalog):
    await handle_update(event(1), settings, store)
    await deliver_all(bot, store)
    await pick(bot, store, settings, 2, buttons(bot)["Explore"])
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    first = await queue.next_run(int(time()), 60)
    await queue.finish(first, error="Worker unavailable")
    await queue.cleaned(first)
    await handle_update(event(3, "/retry"), settings, store)
    retry = await queue.next_run(int(time()), 60)
    assert retry.input == first.input and retry.stage == first.stage
    await queue.finish(retry, result={"answer": "No open questions."})
    await queue.cleaned(retry)
    await deliver_all(bot, store)
    assert await queue.next_run(int(time()), 60) is None
    await handle_update(event(4, "Can we discuss the trade-offs?"), settings, store)
    followup = await queue.next_run(int(time()), 60)
    await queue.finish(followup, result={"answer": "Here are the trade-offs."})
    await queue.cleaned(followup)
    await deliver_all(bot, store)
    assert await queue.next_run(int(time()), 60) is None
    reply = bot.send_message.await_args.kwargs
    assert reply["text"].startswith("Here are the trade-offs.\n")
    await pick(bot, store, settings, 5, reply["reply_markup"].inline_keyboard[0][0].callback_data)
    assert (await store.claim_preparation()).mode == start_modes.DRAFT


async def test_notes_suppress_chooser_and_prevent_conversation_retry(settings, store, bot, catalog):
    await handle_update(event(1), settings, store)
    await deliver_all(bot, store)
    explore = buttons(bot)["Explore"]
    await handle_update(event(2, "/notes"), settings, store)
    await deliver_all(bot, store)
    await handle_update(event(3, "Keep this private"), settings, store)
    await handle_update(event(4, "RePoS: ui\nAnother note"), settings, store)
    assert not await deliver_one(bot, store)
    await handle_update(event(5, "/notes"), settings, store)
    await pick(bot, store, settings, 6, explore)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 60)
    await queue.finish(run, error="Worker unavailable")
    await queue.cleaned(run)
    await handle_update(event(7, "/notes"), settings, store)
    await handle_update(event(8, "/retry"), settings, store)
    await handle_update(event(9, "Still private"), settings, store)
    assert await store.notes_mode(-42, 10)
    assert await queue.next_run(int(time()), 60) is None
    await handle_update(event(10, "/notes"), settings, store)
    await handle_update(event(11, "/retry"), settings, store)
    assert (await queue.next_run(int(time()), 60)).input == "Sample request"


async def test_failed_explore_cannot_reopen_after_cleanup(settings, store, bot, catalog):
    await handle_update(event(1), settings, store)
    await deliver_all(bot, store)
    await pick(bot, store, settings, 2, buttons(bot)["Explore"])
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 60)
    await queue.finish(run, error="Worker unavailable")
    await queue.cleaned(run)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("INSERT INTO artifact_jobs VALUES (1, 'done', 1, NULL)")
    await handle_update(event(3, "/ask"), settings, store)
    await handle_update(event(4, "/retry"), settings, store)
    task = await store.task(-42, 10)
    assert task.state == "FAILED" and task.failure.stage == start_modes.EXPLORE
    assert await queue.next_run(int(time()), 60) is None


async def test_stale_start_from_missing_topic_does_not_dispatch(settings, store, bot, catalog):
    from harn import task_topics

    await handle_update(event(1), settings, store)
    await deliver_all(bot, store)
    keys = buttons(bot)
    await handle_update(event(2, "/ask"), settings, store)
    async with store.engine.begin() as conn:
        await task_topics.mark_missing(conn, -42, 10)
    await pick(bot, store, settings, 3, keys["Explore"])
    assert await store.claim_preparation() is None
    assert not await deliver_one(bot, store)


async def test_draft_handoff_is_single_use_across_restart(settings, store, open_store, bot, catalog):
    await handle_update(event(1, "RePoS: api\nDraft this"), settings, store)
    await deliver_all(bot, store)
    keys = buttons(bot)
    await pick(bot, store, settings, 2, keys["Ask"])
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    conversation = await queue.next_run(int(time()), 60)
    thread = str(uuid4())
    assert await queue.launched(conversation)
    await queue.thread(conversation, thread)
    await queue.finish(conversation, result={"answer": "Ready to draft."})
    await queue.cleaned(conversation)
    await deliver_all(bot, store)
    shortcut = buttons(bot)["Draft specification"]
    await store.engine.dispose()
    store = await open_store()
    assert (await store.task(-42, 10)).draft_action
    await pick(bot, store, settings, 3, shortcut)
    await pick(bot, store, settings, 3, shortcut)
    await pick(bot, store, settings, 4, shortcut)
    await pick(bot, store, settings, 5, keys["Ask"])
    job = await store.claim_preparation()
    assert job.mode == start_modes.DRAFT
    await store.finish_preparation(job, None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 60)
    assert (run.stage, run.input, run.resume_thread) == ("SPEC_DRAFTING", "Draft this", thread)
    await queue.finish(run, result={"questions": ["Which output?"]})
    await queue.cleaned(run)
    assert await queue.next_run(int(time()), 60) is None


async def test_auto_scope_and_question_free_completion_after_restart(settings, store, open_store, bot, catalog, db_path):
    await handle_update(event(1, "/auto", thread_id=None, is_topic=False), settings, store)
    await handle_update(event(2, "/auto", thread_id=11), settings, store)
    await deliver_all(bot, store)
    assert all("registered task's original topic" in call.kwargs["text"] for call in bot.send_message.await_args_list)
    assert not await store.task(-42, 11)
    await handle_update(event(3), settings, store)
    await deliver_all(bot, store)
    explore = buttons(bot)["Explore"]
    assert not (await store.task(-42, 10)).auto_enabled
    await handle_update(event(4, "/auto", user_id=8), settings, store)
    assert not await store.was_processed(4)
    await pick(bot, store, settings, 5, explore)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    first = await queue.next_run(int(time()), 60)
    thread = str(uuid4())
    assert await queue.launched(first)
    await queue.thread(first, thread)
    enable = event(6, "/auto")
    await handle_update(enable, settings, store)
    await queue.finish(first, result={"questions": ["Which output?"]})
    await queue.cleaned(first)
    await deliver_all(bot, store)
    assert await store.claim_preparation() is None
    assert any("Which output?" in call.kwargs["text"] for call in bot.send_message.await_args_list)
    await store.engine.dispose()
    store = await open_store()
    await handle_update(enable, settings, store)
    await handle_update(event(7, "/details"), settings, store)
    await deliver_all(bot, store)
    assert "Automation: on" in bot.send_message.await_args.kwargs["text"]
    await handle_update(event(8, "JSON output"), settings, store)
    queue = DraftQueue(store.engine, settings)
    followup = await queue.next_run(int(time()), 60)
    assert followup.resume_thread == thread
    await queue.finish(followup, result={"answer": "No further questions."})
    await queue.finish(followup, result={"answer": "Repeated completion."})
    await queue.cleaned(followup)
    await handle_update(event(9, "/auto"), settings, store)
    await store.engine.dispose()
    store = await open_store()
    job = await store.claim_preparation()
    assert job.mode == start_modes.DRAFT and not (await store.task(-42, 10)).auto_enabled
    await store.finish_preparation(job, None)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT user_id FROM automation_grants WHERE disabled_at IS NOT NULL").fetchall() == [(7,)]
        assert db.execute("SELECT run_id FROM draft_runs WHERE automation_id IS NOT NULL").fetchall() == [(followup.run_id,)]
    draft = await DraftQueue(store.engine, settings).next_run(int(time()), 60)
    assert (draft.stage, draft.resume_thread) == ("SPEC_DRAFTING", thread)


@pytest.mark.parametrize("mode,switched_off", [("Explore", True), ("Ask", False)])
async def test_auto_does_not_promote_ask_or_run_after_off(mode, switched_off, settings, store, bot, catalog):
    await handle_update(event(1), settings, store)
    await deliver_all(bot, store)
    await pick(bot, store, settings, 2, buttons(bot)[mode])
    await handle_update(event(3, "/auto"), settings, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 60)
    if switched_off:
        await handle_update(event(4, "/auto"), settings, store)
    await queue.finish(run, result={"answer": "Ready."})
    await deliver_all(bot, store)
    assert "Draft specification" in buttons(bot)
    assert ("Auto" in buttons(bot)) == switched_off
    assert not await store.claim_preparation()
    if switched_off:
        await handle_update(event(5, "/auto"), settings, store)
        await store.check_auto_approvals(settings)
        assert not await store.claim_preparation()


@pytest.mark.parametrize("first", ["Auto", "long result", "Draft specification", "follow-up", "already on"])
async def test_explore_auto_is_bound_to_one_current_result(first, settings, store, bot, catalog, db_path):
    await handle_update(event(1), settings, store)
    await deliver_all(bot, store)
    await pick(bot, store, settings, 2, buttons(bot)["Explore"])
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 60)
    answer = "No open questions."
    if first == "long result":
        answer = "Exploration details.\n" * 500 + answer
    await queue.finish(run, result={"answer": answer})
    await queue.cleaned(run)
    await deliver_all(bot, store)
    result = bot.send_message.await_args.kwargs
    assert "enables task automation through eligible releases" in result["text"]
    keys = buttons(bot)
    assert tuple(keys) == ("Draft specification", "Auto")

    async def click(number, action, **kwargs):
        await handle_update(release_event(number, keys[action], result["reply_markup"].inline_keyboard,
                                          **{"topic": 10, **kwargs}), settings, store, bot)

    for number, where in enumerate(({"actor": 8}, {"topic": 11}, {"message_id": 801}), 3):
        await click(number, "Auto", **where)
    assert not (await store.task(-42, 10)).auto_enabled
    assert not await store.claim_preparation()
    if first == "follow-up":
        await handle_update(event(6, "One more question"), settings, store)
        await click(7, "Auto")
        assert not await store.claim_preparation()
        assert not (await store.task(-42, 10)).auto_enabled
        return
    if first == "already on":
        await handle_update(event(6, "/auto"), settings, store)
    elif first == "Draft specification":
        await click(6, first)
    await asyncio.gather(click(7, "Auto"), click(7, "Auto"))
    await click(8, "Draft specification")
    auto = first != "Draft specification"
    assert (await store.task(-42, 10)).auto_enabled == auto
    job = await store.claim_preparation()
    assert job.mode == start_modes.DRAFT
    await store.finish_preparation(job, None)
    assert not await store.claim_preparation()
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM draft_runs WHERE stage='SPEC_DRAFTING'").fetchone() == (1,)
        assert db.execute("SELECT user_id FROM automation_grants").fetchall() == ([(7,)] if auto else [])
        assert db.execute("SELECT run_id FROM draft_runs WHERE automation_id IS NOT NULL").fetchall() == (
            [(run.run_id,)] if auto else [])


async def test_concurrent_followups_bind_to_the_first_thread_at_reservation(settings, store, bot, catalog):
    await handle_update(event(1), settings, store)
    await deliver_all(bot, store)
    await pick(bot, store, settings, 2, buttons(bot)["Ask"])
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    first = await queue.next_run(int(time()), 60)
    await asyncio.gather(*(handle_update(event(i, text), settings, store) for i, text in [
        (3, "First question"), (4, "Second question"), (3, "First question"),
    ]))
    thread = str(uuid4())
    await queue.launched(first)
    await queue.thread(first, thread)
    await queue.finish(first, result={"answer": "Ready"})
    await queue.cleaned(first)
    inputs = []
    for _ in range(2):
        run = await queue.next_run(int(time()), 60)
        assert run.resume_thread == thread
        inputs.append(run.input)
        await queue.finish(run, result={"answer": "Done"})
        await queue.cleaned(run)
    assert sorted(inputs) == ["First question", "Second question"]
    assert await queue.next_run(int(time()), 60) is None
