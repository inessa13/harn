"""A real Git remote and SQLite journal with simulated Actions, Telegram and worker turns."""

import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import EditMessageReplyMarkup

from harn import ci_recovery, github_actions as actions, rebases, release_controls, release_progress, release_runs, task_releases
from harn.git_urls import Host
from harn.interfaces import Blocked, Failure, ProviderError
from harn.telegram import deliver_one, handle_update
from tests.fixtures import event, release_event
from tests.test_rebase_git import git
from tests.test_rebases import begin, question, setup, status, turn, verify
from tests.test_recording import TOPIC
from tests.test_release_runs import actor

pytestmark = pytest.mark.asyncio


async def scenario(store, settings, tmp_path, monkeypatch):
    host = await setup(store, settings, tmp_path, monkeypatch, changed=("api",), conflict=False, task_id=29)
    host.repository = host.repo
    host.runs = {9: actions.Run(9, 42, 1, "failure")}
    host._read = AsyncMock(return_value={"jobs": []})
    monkeypatch.setattr(actions, "supported", lambda url: url == host.p.repository)

    async def current(api, live):
        assert api == host
        return host.runs

    monkeypatch.setattr(actions, "current", current)
    return host


async def buttons(settings, store, update=9000):
    await handle_update(event(update, "/details", thread_id=TOPIC), settings, store)
    async with store.engine.begin() as conn:
        reply, markup = (await conn.exec_driver_sql(
            "SELECT reply,markup FROM processed_updates WHERE update_id=?", (update,))).one()
        assert "GitHub Actions failed" in reply
        await release_controls.bind(conn, actor.chat_id, TOPIC, 800, markup)
    controls = json.loads(markup)["inline_keyboard"]
    assert [b["text"] for line in controls[:2] for b in line] == [
        "🔧 Fix with Codex", "🔄 Retry CI", "View CI", "View PR"]
    assert controls[1][0]["url"].endswith("/actions/runs/42")
    return controls


async def test_actions_and_durable_fix_acknowledgement(store, settings, tmp_path, monkeypatch, open_store, bot):
    host = await scenario(store, settings, tmp_path, monkeypatch)
    offline = AsyncMock(side_effect=ProviderError(Host.GITHUB, "checks", Failure.TRANSPORT))
    with monkeypatch.context() as unavailable:
        unavailable.setattr(actions, "current", offline)
        await handle_update(event(8199, "/actions", thread_id=TOPIC), settings, store)
    for update, command in enumerate(("/status", "/actions", "/details"), 8200):
        await handle_update(event(update, command, thread_id=TOPIC), settings, store)
    async with store.engine.begin() as conn:
        plain, compact, details = (await conn.exec_driver_sql("""
            SELECT reply,markup FROM processed_updates WHERE update_id BETWEEN 8200 AND 8202 ORDER BY update_id
        """)).all()
        assert compact.reply == plain.reply and "GitHub Actions failed" in details.reply
        offline_reply = (await conn.exec_driver_sql("SELECT reply,markup FROM processed_updates WHERE update_id=8199")).one()
        assert offline_reply.reply == plain.reply and "ci:fix:" not in offline_reply.markup
        keyboard = json.loads(compact.markup)["inline_keyboard"]
        assert [[button["text"] for button in line] for line in keyboard] == [
            [button["text"] for button in line] for line in json.loads(details.markup)["inline_keyboard"]]
        await release_controls.bind(conn, actor.chat_id, TOPIC, 800, compact.markup)
    fix = keyboard[0][0]["callback_data"]
    host.runs[9] = actions.Run(9, 42, 2, "failure")
    assert await ci_recovery.callback(settings, store, actor, fix, 800) == ci_recovery.STALE
    host.runs[9] = actions.Run(9, 42, 1, "failure")
    results = await asyncio.gather(*(ci_recovery.callback(settings, store, replace(actor, update_id=update), fix, 800)
                                     for update in (8204, 8205)))
    assert sum("requested" in response for response in results) == 1
    await store.engine.dispose()
    store = await open_store()
    assert await ci_recovery.callback(settings, store, actor, fix, 800) == ci_recovery.STALE
    bot.edit_message_reply_markup.side_effect = TelegramForbiddenError(
        EditMessageReplyMarkup(chat_id=actor.chat_id, message_id=800), "denied",
    )
    assert await release_controls.edit(bot, store, actor.chat_id, 800)
    edited = bot.edit_message_reply_markup.await_args.kwargs["reply_markup"].inline_keyboard
    assert not any((button.callback_data or "").startswith("ci:") for row in edited for button in row)
    assert any(button.text == "View CI" for row in edited for button in row)
    async with store.engine.connect() as conn:
        progress = await release_progress.load(conn, host.p.task_id)
        assert progress.headline == "fix" and "CI repair requested" in progress.render()
    while await deliver_one(bot, store):
        pass
    assert sum("Fix with Codex requested" in call.kwargs["text"] for call in bot.send_message.await_args_list) == 1


async def last(store):
    async with store.engine.connect() as conn:
        return (await release_runs.published(conn, 29))[0]


async def test_immediate_release_failure(store, settings, tmp_path, monkeypatch):
    host = await scenario(store, settings, tmp_path, monkeypatch)
    key = await begin(store, settings, host, "s")
    await rebases.poll(settings, store)
    await verify(store)
    await rebases.poll(settings, store)
    await rebases.poll(settings, store)
    host.ready = False
    host.runs[9] = replace(host.runs[9], conclusion=None)
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "UPDATED"
    host.runs[9] = replace(host.runs[9], conclusion="failure")
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "FAILED"
    assert not host.merges and not (await last(store)).busy
    async with store.engine.connect() as conn:
        text, markup = (await conn.exec_driver_sql(
            "SELECT reply,markup FROM release_events WHERE event_key=?", (f"rebase:{key}:FAILED",))).one()
        assert "Release blocked" in text and "Fix with Codex" in markup and "Retry CI" in markup


async def test_legacy_retry(store, settings, tmp_path, monkeypatch, open_store, bot):
    host = await scenario(store, settings, tmp_path, monkeypatch)
    keyboard = await buttons(settings, store)
    retry = keyboard[0][1]["callback_data"]
    click = release_event(9001, retry, keyboard, topic=TOPIC)
    monkeypatch.setattr(actions, "retry", AsyncMock(side_effect=ProviderError(host.repo.host, "retry", Failure.UNCERTAIN)))
    await asyncio.gather(*(handle_update(click, settings, store, bot) for _ in range(2)))
    key = (await last(store)).rebase.token
    await rebases.poll(settings, store)
    actions.retry.assert_awaited_once_with(host, host.runs[9])
    store = await open_store()
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE rebases SET updated=updated-100 WHERE token=?", (key,))
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "RETRY_UNKNOWN"
    host.runs[9] = actions.Run(9, 42, 2, None)
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "CI_WAIT"
    host.runs[9] = actions.Run(9, 42, 2, "failure")
    await rebases.poll(settings, store)
    p = await last(store)
    assert p.sha == p.original and not p.busy and p.rebase.phase == "FAILED"
    assert not host.pushes and not host.merges and actions.retry.await_count == 1
    assert await ci_recovery.callback(settings, store, actor, retry, 800) == ci_recovery.STALE
    async with store.engine.connect() as conn:
        assert (await conn.exec_driver_sql("SELECT count(*) FROM rebase_checks")).scalar_one() == 0
        assert (await conn.exec_driver_sql("SELECT count(*) FROM ci_failures")).scalar_one() == 2


@pytest.mark.parametrize("outcome", ["success", "drift", "failed", "bypass"])
async def test_fix(store, settings, tmp_path, monkeypatch, open_store, bot, outcome):
    host = await scenario(store, settings, tmp_path, monkeypatch)
    keyboard = await buttons(settings, store)
    fix = keyboard[0][0]["callback_data"]
    for invalid in (replace(actor, thread_id=5), replace(actor, user_id=33)):
        assert await ci_recovery.callback(settings, store, invalid, fix, 800) == ci_recovery.STALE
    assert await ci_recovery.callback(settings, store, actor, fix, 799) == ci_recovery.STALE
    host.runs[9] = actions.Run(9, 42, 2, "failure")
    assert await ci_recovery.callback(settings, store, actor, fix, 800) == ci_recovery.STALE
    host.runs[9] = actions.Run(9, 42, 1, "failure")
    assert "requested" in await ci_recovery.callback(settings, store, actor, fix, 800)
    key = (await last(store)).rebase.token
    with pytest.raises(Blocked):
        await task_releases.lookup(store, actor, alias=host.p.alias)
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "RESOLVING"
    if outcome == "success":
        run = await turn(store, settings, question)
        assert "regression test" in run.input
        prompt = event(801, thread_id=TOPIC).message
        bot.send_message.return_value = prompt
        while await deliver_one(bot, store):
            pass
        assert "CI fix" in bot.send_message.await_args.kwargs["text"]
        await handle_update(event(9004, "Use both", thread_id=TOPIC, reply_to_message=prompt), settings, store)
        await rebases.poll(settings, await open_store())
    result = {"summary": "Handle cancellation", "edits": [
        {"path": "davo/cancel.py" if outcome != "bypass" else ".github/workflows/ci.yml",
         "old": "", "new": "def cancel():\n    return 130\n"},
        {"path": "tests/test_cancel.py", "old": "", "new":
         "from davo.cancel import cancel\n\ndef test_cancel():\n    assert cancel() == 130\n"}]}
    run = await turn(store, settings, result)
    if outcome == "success":
        assert run.resume_thread and "Use both" in run.input
    await rebases.poll(settings, store)
    if outcome == "bypass":
        assert (await status(store, key)).phase == "FAILED" and not host.pushes
        return
    check = await verify(store, int(outcome == "failed"))
    if outcome == "drift":
        host.reported = host.master
    push = rebases.push_verified

    def lost(*args, **kwargs):
        push(*args, **kwargs)
        raise TimeoutError

    monkeypatch.setattr(rebases, "push_verified", lost)
    await rebases.poll(settings, store)
    if outcome != "success":
        assert not host.pushes and (await status(store, key)).phase == "FAILED"
        assert (await last(store)).sha == host.p.sha
        return
    store = await open_store()
    await rebases.poll(settings, store)
    assert (await last(store)).sha == check.sha
    assert git(host.remote, "rev-parse", "ai/task-29^") == host.p.sha
    host.runs.clear()
    await rebases.poll(settings, store)
    assert (await status(store, key)).phase == "UPDATED"
    host.runs[9] = actions.Run(9, 55, 1, "success")
    await rebases.poll(settings, store)
    await store.toggle_auto(replace(actor, update_id=9020), settings)
    await task_releases.check_automation(settings, store)
    await task_releases.check_releases(settings, store)
    p = await last(store)
    assert p.rebase.phase == "DONE" and not p.busy and not p.broken
    assert p.sha == check.sha and p.original == host.p.sha and p.pr_number == host.p.pr_number
    assert len(host.pushes) == 1 and not host.merges
    async with store.engine.connect() as conn:
        assert (await conn.exec_driver_sql("SELECT state FROM tasks WHERE id=29")).scalar_one() == "IMPLEMENTED"
        assert (await conn.exec_driver_sql("SELECT count(*) FROM release_attempts")).scalar_one() == 0
        text, markup = (await conn.exec_driver_sql(
            "SELECT reply,markup FROM release_events WHERE event_key=?", (f"rebase:{key}:DONE",))).one()
        assert "confirm Release" in text and "rel:s:" in markup


async def test_retry_passes_and_requires_release(store, settings, tmp_path, monkeypatch):
    host = await scenario(store, settings, tmp_path, monkeypatch)
    keyboard = await buttons(settings, store)
    retry = keyboard[0][1]["callback_data"]
    monkeypatch.setattr(actions, "retry", AsyncMock())
    assert "requested" in await ci_recovery.callback(settings, store, actor, retry, 800)
    await rebases.poll(settings, store)
    host.runs[9] = actions.Run(9, 42, 2, "success")
    await rebases.poll(settings, store)
    p = await last(store)
    assert p.rebase.phase == "DONE" and p.sha == p.original and not host.pushes
    for i, cmd in enumerate(("/status", "/details"), 9200):
        await handle_update(event(i, cmd, thread_id=TOPIC), settings, store)
        async with store.engine.connect() as conn:
            text = (await conn.exec_driver_sql(
                "SELECT reply FROM processed_updates WHERE update_id=?", (i,))).scalar_one()
            assert "confirm Release" in text
    assert not host.merges


@pytest.mark.parametrize("merge_state,reason", [("dirty", "conflicts"), ("blocked", "branch protection")])
async def test_merge_restriction_without_ci_failure(store, settings, tmp_path, monkeypatch, merge_state, reason):
    host = await scenario(store, settings, tmp_path, monkeypatch)
    head = host.p.sha
    host.master = host.destination = git(host.remote, "rev-parse", head + "^^")
    git(host.remote, "update-ref", "refs/heads/master", host.master)
    host.ready = False
    host.runs[9] = replace(host.runs[9], conclusion="success")
    live = await host.inspect_pull(host.pr.number)
    host.inspect_pull = AsyncMock(return_value=replace(live, merge_state=merge_state))
    with pytest.raises(Blocked, match=reason):
        await task_releases.proposal(settings, host.p, waiting=True)
    assert not host.merges
