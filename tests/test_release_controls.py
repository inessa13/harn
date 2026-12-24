import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import SendMessage

from harn import rebases, release_controls, release_runs, task_releases
from harn.catalog import CatalogUnavailable
from harn.interfaces import Failure, ProviderError, PullState
from harn.storage import PendingReply
from harn.telegram import deliver_one, handle_update, prepare_release_keyboard
from tests.fixtures import approval_event, event, release_event
from tests.test_rebases import external_push, git, replace_pr, resolution, setup, status, turn, verify
from tests.test_release_runs import actor

pytestmark = pytest.mark.asyncio
method = SendMessage(chat_id=-42, text="test")


async def rows(store, sql):
    async with store.engine.connect() as conn:
        return (await conn.exec_driver_sql(sql)).all()


async def buttons(store, link=False):
    markup = (await rows(store, "SELECT markup FROM publication_events"))[0].markup
    keyboard = json.loads(markup)["inline_keyboard"]
    for row in keyboard:
        for button in row[:]:
            if button.get("callback_data", "").startswith("rel:s:"):
                row.insert(0, dict(text=button["text"].replace("🚀 Release", "🔄 Rebase"),
                                   callback_data=button["callback_data"].replace("rel:s:", "rel:b:")))
    if link:
        keyboard.append([dict(text="View deployment", url="https://example.org/run")])
    return keyboard


def tap(n, keyboard, i=0, j=0, **kwargs):
    return release_event(n, keyboard[i][j]["callback_data"], keyboard, **kwargs)


async def response(store, update):
    row, = await rows(store, f"SELECT * FROM processed_updates WHERE update_id={update}")
    assert row.thread_id == actor.thread_id and row.chat_id == actor.chat_id
    return row.reply, json.loads(row.markup)["inline_keyboard"] if row.markup else []


async def test_cancel_restores_fresh_source_actions(settings, store, bot, tmp_path, monkeypatch):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False)
    keyboard = await buttons(store)
    await handle_update(tap(8090, keyboard, j=1), settings, store, bot)
    text, confirm = await response(store, 8090)
    assert "No conflicts detected" in text and "Run saved tests" in text
    await handle_update(tap(8091, confirm, j=1, message_id=801), settings, store, bot)
    assert await release_controls.edit(bot, store)
    restored = [[button.model_dump(exclude_none=True) for button in row]
                for row in bot.edit_message_reply_markup.await_args.kwargs["reply_markup"].inline_keyboard]
    restored_project = next(row for row in restored if row[0]["text"] == "🔄 Rebase api")
    assert restored_project[1]["callback_data"] != keyboard[0][1]["callback_data"]
    await handle_update(tap(8092, keyboard, j=1), settings, store, bot)
    assert not await store.was_processed(8092)
    await handle_update(tap(8093, [restored_project], j=1), settings, store, bot)
    assert await store.was_processed(8093) and not host.pushes


async def test_current_release_keyboard_has_no_rebase(settings, store, tmp_path, monkeypatch):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False)
    external_push(tmp_path, host)
    keyboard = await buttons(store)
    reply = PendingReply(1, actor.chat_id, actor.thread_id, "Test", "command", json.dumps(dict(inline_keyboard=keyboard)))
    rendered = await prepare_release_keyboard(settings, store, reply)
    assert "Release api" in rendered.markup and "Rebase api" not in rendered.markup


async def test_inconclusive_preview_cannot_authorize_release(settings, store, tmp_path, monkeypatch, bot):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False)

    def unavailable(*args):
        raise task_releases.Blocked("Replay unavailable.")

    monkeypatch.setattr(task_releases, "classify", unavailable)
    await handle_update(tap(8090, await buttons(store), j=1), settings, store, bot)
    text, keyboard = await response(store, 8090)
    assert "Rebase required. The replay could not be checked safely." in text
    assert [button["text"] for button in keyboard[0]] == ["Cancel"]
    assert not await rows(store, "SELECT * FROM rebases")
    assert not host.pushes and not host.merges


@pytest.mark.parametrize("first", [0, 1])
async def test_legacy_selection_race(settings, store, bot, tmp_path, monkeypatch, first):
    host = await setup(store, settings, tmp_path, monkeypatch)
    keyboard = await buttons(store, link=True)
    started, resume = asyncio.Event(), asyncio.Event()
    original = host.inspect_pull

    async def blocked(number):
        started.set()
        await resume.wait()
        return await original(number)

    host.inspect_pull = AsyncMock(side_effect=blocked)
    update = tap(8100, keyboard, j=first)
    pending = asyncio.create_task(handle_update(update, settings, store, bot))
    await asyncio.wait_for(started.wait(), 5)
    bot.answer_callback_query.assert_awaited_once()
    edit = bot.edit_message_reply_markup
    assert [b[0].text for b in edit.await_args.kwargs["reply_markup"].inline_keyboard] == [
        "🔄 Rebase ui", "View deployment"
    ]
    await handle_update(tap(8101, keyboard, j=1-first, actor=8), settings, store, bot)
    await handle_update(update, settings, store, bot)
    edit.assert_awaited_once()
    resume.set()
    await pending
    host.inspect_pull.assert_awaited_once()
    assert len(await rows(store, "SELECT * FROM release_previews")) == 1
    await handle_update(tap(8102, keyboard, i=1), settings, store, bot)
    assert [b[0].text for b in edit.await_args.kwargs["reply_markup"].inline_keyboard] == ["View deployment"]
    assert not host.pushes


@pytest.mark.parametrize("stale", [True, False])
async def test_ownership_and_single_consumption(settings, store, bot, tmp_path, monkeypatch, stale):
    host = await setup(store, settings, tmp_path, monkeypatch)
    keyboard = await buttons(store)
    await handle_update(tap(8100, keyboard), settings, store, bot)
    _, confirm = await response(store, 8100)
    token = confirm[0][0]["callback_data"][6:]
    bot.edit_message_reply_markup.reset_mock()
    for n, kwargs in enumerate([dict(actor=8), dict(actor=99), dict(topic=70), dict(is_bot=True)], 8101):
        await handle_update(tap(n, confirm, message_id=801, **kwargs), settings, store, bot)
    await handle_update(approval_event(8105, "rel:c:" + token), settings, store, bot)
    await handle_update(tap(8106, confirm, message_id=800), settings, store, bot)
    bot.edit_message_reply_markup.assert_not_awaited()
    assert await release_runs.pending(store, actor, token)
    if stale:
        async with store.engine.begin() as conn:
            await conn.exec_driver_sql("UPDATE release_previews SET generation=88")
    await asyncio.gather(*(handle_update(tap(8110+i, confirm, j=i, message_id=801), settings, store, bot)
                           for i in range(2)))
    bot.edit_message_reply_markup.assert_awaited_once_with(chat_id=-42, message_id=801, reply_markup=None)
    assert not await release_runs.pending(store, actor, token)
    replies = await rows(store, "SELECT reply FROM processed_updates WHERE update_id>8100")
    assert len(replies) == 1 and any(message in replies[0].reply for message in ("/details", "cancelled"))
    assert len(await rows(store, "SELECT * FROM rebases")) == int("requested" in replies[0].reply)
    assert not host.pushes


@pytest.mark.parametrize("error", ["rate", "missing", "forbidden"])
async def test_recover_edit_and_pending(settings, store, bot, tmp_path, monkeypatch, open_store, error):
    host = await setup(store, settings, tmp_path, monkeypatch)
    keyboard = await buttons(store)
    update = tap(8200, keyboard)
    msg = replace(actor, update_id=8200)
    query = update.callback_query
    assert await release_controls.claim(store, msg, query.message, query.data)
    edit = bot.edit_message_reply_markup
    if error == "rate":
        edit.side_effect = TelegramRetryAfter(method=method, message="limited", retry_after=10)
    else:
        edit.side_effect = TelegramBadRequest(method=method, message="message to edit not found" if error == "missing" else "can't edit")
    await release_controls.edit(bot, store)
    store = await open_store()
    await release_controls.recover(store)
    await release_controls.recover(store)
    edit.side_effect = None
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE release_messages SET edit_at=0 WHERE edit_at IS NOT NULL")
    await handle_update(update, settings, store, bot)
    while await deliver_one(bot, store):
        pass
    assert edit.await_count == 1 + (error == "rate")
    assert "restarted" in bot.send_message.await_args.kwargs["text"]
    bot.send_message.assert_awaited_once()
    assert not await rows(store, "SELECT * FROM release_previews")
    assert not host.pushes


@pytest.mark.parametrize("j", [0, 1])
async def test_live_disagreement_retry(store, bot, settings, tmp_path, monkeypatch, open_store, j):
    host = await setup(store, settings, tmp_path, monkeypatch)
    host.master = git(host.remote, "rev-parse", "master^")
    keyboard = await buttons(store)
    update = tap(8300, keyboard, j=j)
    bot.answer_callback_query.side_effect = TelegramBadRequest(method=method, message="expired")
    bot.edit_message_reply_markup.side_effect = TelegramBadRequest(method=method, message="forbidden")
    await handle_update(update, settings, store, bot)
    bot.send_message.side_effect = TelegramNetworkError(method=method, message="offline")
    assert await deliver_one(bot, store)
    store = await open_store()
    await release_controls.recover(store)
    await handle_update(update, settings, store, bot)
    await handle_update(tap(8301, keyboard, j=1-j), settings, store, bot)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE processed_updates SET next_attempt_at=0 WHERE update_id=8300")
    bot.send_message.side_effect = None
    assert await deliver_one(bot, store)
    sent = bot.send_message.await_args.kwargs
    assert sent["message_thread_id"] == actor.thread_id
    for value in ("Task #11", "Release" if j else "Rebase", "Project: api", "#8", "Stage:", "master",
                  git(host.remote, "rev-parse", "master")[:7], host.master[:7], "GitHub API", "No branch update", "/details"):
        assert value in sent["text"]
    assert host.master not in sent["text"]
    assert not await deliver_one(bot, store)
    assert not await rows(store, "SELECT * FROM release_previews")
    assert not host.pushes and not host.merges and not host.deployments


@pytest.mark.parametrize("reason,expected", [
    ("catalog", "catalog"), ("denied", "HTTP 403"), ("unexpected", "operator"),
    ("busy", "unresolved"), ("changed", "revisions disagree"), ("draft", "draft"), ("target", "targets master"),
])
async def test_safe_refusal(store, bot, settings, tmp_path, monkeypatch, reason, expected):
    host = await setup(store, settings, tmp_path, monkeypatch)
    if reason == "catalog":
        def offline(*args, **kwargs):
            raise CatalogUnavailable("secret")
        monkeypatch.setattr(task_releases, "load_catalog", offline)
    elif reason == "denied":
        host.inspect_pull = AsyncMock(side_effect=ProviderError(host.repo.host, "read", Failure.DENIED, 403))
    elif reason == "unexpected":
        host.inspect_pull = AsyncMock(side_effect=RuntimeError("secret"))
    elif reason == "busy":
        async with store.engine.begin() as conn:
            await release_runs.reserve(conn, release_runs.service(host.p.repository), "secret")
    elif reason == "changed":
        host.reported = host.master
    elif reason == "draft":
        host.inspect_pull = AsyncMock(return_value=replace(await host.inspect_pull(8), draft=True))
    else:
        host.pr = replace(host.pr, target="secret")
    await handle_update(tap(8400, await buttons(store)), settings, store, bot)
    text, markup = await response(store, 8400)
    assert expected in text and "secret" not in text and "/details" in text and not markup
    assert not await rows(store, "SELECT * FROM release_previews")


async def test_serialized_edits(store, bot, settings, tmp_path, monkeypatch):
    await setup(store, settings, tmp_path, monkeypatch)
    keyboard = await buttons(store)
    started, resume = asyncio.Event(), asyncio.Event()

    async def delayed(**kwargs):
        started.set()
        await resume.wait()

    edit = bot.edit_message_reply_markup
    edit.side_effect = delayed
    a = asyncio.create_task(handle_update(tap(8500, keyboard), settings, store, bot))
    await asyncio.wait_for(started.wait(), 5)
    b = asyncio.create_task(handle_update(tap(8501, keyboard, i=1), settings, store, bot))
    async with asyncio.timeout(5):
        while bot.answer_callback_query.await_count != 2:
            await asyncio.sleep(0.01)
    edit.assert_awaited_once()
    resume.set()
    await asyncio.gather(a, b)
    assert edit.await_count == 2 and edit.await_args.kwargs["reply_markup"] is None
    assert not await release_controls.edit(bot, store)


@pytest.mark.parametrize("mode", [0, 1])
async def test_conflicted_action_through_telegram(store, bot, settings, tmp_path, monkeypatch, open_store, mode):
    host = await setup(store, settings, tmp_path, monkeypatch)
    host.destination = git(host.remote, "rev-parse", "master^")
    host.ready = False
    keyboard = await buttons(store)
    await handle_update(tap(8600, keyboard, j=mode), settings, store, bot)
    preview, confirmation = await response(store, 8600)
    assert preview.startswith("Confirm release" if mode else "Confirm rebase")
    assert f"Current master: {host.master[:7]}" in preview and host.destination[:7] in preview
    assert "Conflicts detected. Resolve conflicts starts Codex." in preview and "Run saved tests" in preview
    assert [button["text"] for button in confirmation[0]] == ["Resolve conflicts", "Cancel"]
    await rebases.poll(settings, store)
    assert not await rows(store, "SELECT * FROM rebase_turns")
    if mode:
        assert "fresh release confirmation" in preview and "Merge into master" not in preview
    assert bot.edit_message_reply_markup.await_args.kwargs["reply_markup"].inline_keyboard[0][0].text.endswith("ui")
    store = await open_store()
    await release_controls.recover(store)
    update = tap(8601, confirmation, message_id=802)
    await handle_update(update, settings, store, bot)
    store = await open_store()
    await release_controls.recover(store)
    await handle_update(update, settings, store, bot)
    assert bot.edit_message_reply_markup.await_args.kwargs["reply_markup"] is None
    row, = await rows(store, "SELECT * FROM rebases")
    assert row.master == host.master and not host.pushes
    await rebases.poll(settings, store)
    await turn(store, settings, resolution)
    await rebases.poll(settings, store)
    check = await verify(store)
    host.destination, host.ready = host.master, True
    for _ in range(3):
        await rebases.poll(settings, store)
    assert (await status(store, row.token)).phase == "DONE"
    assert host.pushes == [(check.sha + ":refs/heads/ai/task-11", (11, host.p.sha))]
    await task_releases.check_releases(settings, store)
    assert not host.merges and not host.deployments
    if mode:
        notice, = await rows(store, "SELECT * FROM release_events WHERE reply LIKE '%Confirm release%'")
        fresh = json.loads(notice.markup)["inline_keyboard"]
        assert fresh != confirmation
        await handle_update(tap(8602, fresh, message_id=803), settings, store, bot)
        await task_releases.check_releases(settings, store)
        assert host.merges == [check.sha] and host.deployments == ["f" * 40]


async def test_staging_changed(store, settings, tmp_path, bot, monkeypatch):
    host = await setup(store, settings, tmp_path, monkeypatch)
    await handle_update(tap(8700, await buttons(store), j=1), settings, store, bot)
    _, confirmation = await response(store, 8700)
    host.preflight = AsyncMock(return_value={"sha": host.p.sha, "branch": "master", "latest": "1"})
    await handle_update(tap(8701, confirmation, message_id=801), settings, store, bot)
    text, _ = await response(store, 8701)
    assert "Staging changed" in text and host.master[:7] in text and host.p.sha[:7] in text
    assert not await rows(store, "SELECT * FROM rebases")


async def test_crash_before_confirmation_commit(store, settings, tmp_path, bot, monkeypatch, open_store):
    host = await setup(store, settings, tmp_path, monkeypatch)
    await handle_update(tap(8800, await buttons(store), j=1), settings, store, bot)
    _, confirmation = await response(store, 8800)
    token = confirmation[0][0]["callback_data"][6:]
    update = tap(8801, confirmation, message_id=804)
    host.inspect_pull = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await handle_update(update, settings, store, bot)
    store = await open_store()
    await release_controls.recover(store)
    await handle_update(update, settings, store, bot)
    assert not await release_runs.pending(store, actor, token)
    assert not await rows(store, "SELECT * FROM rebases")
    assert not await rows(store, "SELECT * FROM release_attempts")
    text, _ = await response(store, 8801)
    assert "restarted" in text and "Release" in text and token not in text
    assert not host.pushes and not host.merges and not host.deployments


@pytest.mark.parametrize("release", [False, True])
async def test_confirm_manual_rebase(store, settings, tmp_path, monkeypatch, bot, release):
    host = await setup(store, settings, tmp_path, monkeypatch)
    source = external_push(tmp_path, host)
    replace_pr(host, 9)
    await handle_update(tap(8900, await buttons(store), j=int(release)), settings, store, bot)
    preview, keyboard = await response(store, 8900)
    assert f"Previous PR: #8 {host.p.pr_url}" in preview and f"Pull request: #9 {host.pr.url}" in preview
    assert "Branch updated outside harn" in preview and f"Previously verified: {host.p.sha[:7]}" in preview
    assert f"Current branch: {source[:7]}" in preview and "0 behind / 1 ahead" in preview
    assert f"1. Run saved tests\n2. Mark {source[:7]} as verified" in preview
    assert "Push" not in preview and ("Deploy the merge commit" in preview) == release
    assert not await rows(store, "SELECT * FROM rebases")
    click = tap(8901, keyboard, message_id=802)
    await handle_update(click, settings, store, bot)
    await handle_update(click, settings, store, bot)
    await rebases.poll(settings, store)
    assert (await verify(store)).sha == source
    for _ in range(3):
        await rebases.poll(settings, store)
    await handle_update(event(8902, "/details", thread_id=actor.thread_id), settings, store)
    details, _ = await response(store, 8902)
    assert f"PR #9 {host.pr.url}" in details and f"Verified commit: {source[:7]}" in details
    assert "Branch updated outside harn" in details and "Rebase check: passed" in details
    await task_releases.check_releases(settings, store)
    assert not host.pushes and host.merges == ([source] if release else [])
    assert host.deployments == (["f" * 40] if release else [])


@pytest.mark.parametrize("change", ["absent", "replaced", "cancel"])
async def test_no_implicit_pr_switch(store, settings, tmp_path, monkeypatch, bot, change):
    host = await setup(store, settings, tmp_path, monkeypatch)
    external_push(tmp_path, host)
    if change == "absent":
        host.pr = replace(host.pr, state=PullState.CLOSED)
    await handle_update(tap(8910, await buttons(store), j=1), settings, store, bot)
    preview, keyboard = await response(store, 8910)
    if change == "absent":
        assert "Open a pull request from ai/task-11 to master" in preview and not keyboard
    else:
        if change == "replaced":
            replace_pr(host, 9)
        await handle_update(tap(8911, keyboard, j=int(change == "cancel"), message_id=802), settings, store, bot)
        reply, _ = await response(store, 8911)
        assert ("cancelled" if change == "cancel" else "Pull request changed") in reply
    assert not await rows(store, "SELECT * FROM rebases")
    assert not host.pushes and not host.merges and not host.deployments
