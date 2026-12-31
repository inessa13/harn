import asyncio
import json
import sqlite3
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from harn import reconcile_release
from harn import rebases, release_progress, release_runs, release_versioning as versioning, releases, task_releases
from harn.deployments import Deployments, Run
from harn.interfaces import Blocked
from harn.telegram import deliver_one
from tests.fixtures import event
from tests.test_rebase_git import git
from tests.test_rebases import verify
from tests.test_recording import TOPIC
from tests.test_release_runs import actor
from tests.test_releases import A, B, C, release
from tests.test_site_release import prepare_site, project

ACTIVE = ["public-site", "ru1"]
ENTRY = dict(url=versioning.WS2.url, release_versioning="ws2-v1", release_environments=ACTIVE)


def test_policy(tmp_path):
    assert versioning.environments(versioning.WS2, ENTRY) == tuple(ACTIVE)
    assert versioning.environments(versioning.PERSONAL_SITE, {}) == ("staging",)
    with pytest.raises(Blocked):
        versioning.resolve(versioning.WS2, {"release_versioning": "ws2-v1"})
    with pytest.raises(Blocked):
        versioning.resolve(versioning.PERSONAL_SITE, ENTRY)
    for names in [[], ["ru2"], ["ru1", "ru1"], ACTIVE[::-1]]:
        with pytest.raises(Blocked):
            versioning.resolve(versioning.WS2, dict(ENTRY, release_environments=names))
    git(tmp_path, "init", "-b", "master")
    metadata(tmp_path)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "Baseline")
    policy = versioning.handler(versioning.WS2, "ws2-v1")
    assert policy.plan(tmp_path, "HEAD", "feat: Add missions").version == "0.46.0"
    version = policy.plan(tmp_path, "HEAD", "fix: Correct report")
    assert version.tag == "v0.45.1"
    policy.apply(tmp_path, version)
    policy.validate(tmp_path, "HEAD", version)


def metadata(path, version="0.45.0"):
    (path / "ws").mkdir(exist_ok=True)
    (path / "ws/__init__.py").write_text(f"__version__ = '{version}'\n")
    (path / "pyproject.toml").write_text(f'[project]\nname = "ws"\nversion = "{version}"\n')
    (path / "uv.lock").write_text(f'[[package]]\nname = "ws"\nversion = "{version}"\nsource = {{ virtual = "." }}\n')


async def setup_world(store, settings, tmp_path, monkeypatch, mode):
    monkeypatch.setattr("tests.test_site_release.site_metadata", metadata)
    site = await prepare_site(store, settings, tmp_path, monkeypatch, mode)
    site.title = "Release ws2 0.45.1"
    monkeypatch.setitem(versioning.POLICIES, site.repository, {"ws2-v1": versioning.Ws2Policy()})
    entry = dict(ENTRY, url=site.repository.url)
    monkeypatch.setattr(task_releases, "load_catalog", lambda *a, **kw: {"ui": entry})
    site.environments = {}

    def environment(name):
        async def dispatch(sha, branch):
            assert branch == "master"
            site.deployed.append((name, sha))
            i = len(site.deployed)
            return Run(f"pipeline-{i}", f"https://bitbucket.org/example/ui/pipelines/results/{i}")

        return SimpleNamespace(preflight=site.preflight, dispatch=dispatch,
                               evidence=AsyncMock(return_value=("RELEASED", f"deployment-{name}")))

    site.environments = {name: environment(name) for name in ACTIVE}
    site.for_environment = site.environments.__getitem__
    return site


async def click(store, settings, update, action, key):
    await task_releases.callback(settings, store, replace(actor, update_id=update), action, key)
    with sqlite3.connect(settings.database_path) as db:
        text, buttons = db.execute("SELECT reply,markup FROM processed_updates WHERE update_id=?", (update,)).fetchone()
        if not buttons:
            return text, None
        rows = json.loads(buttons)["inline_keyboard"]
        return text, rows[-1][-1]["callback_data"].split(":")[2]


@pytest.mark.asyncio
@pytest.mark.parametrize("manual,mode,fail", [
    (["ru1"], "open", False), (["public-site"], "supplement", False),
    (ACTIVE, "open", True), (None, "open", False), (None, "supplement", False),
])
async def test_ordered_release(store, settings, tmp_path, monkeypatch, bot, open_store, manual, mode, fail):
    site = await setup_world(store, settings, tmp_path, monkeypatch, mode)
    if manual:
        text, token = await click(store, settings, 8000, "s", str(site.p.selection))
        assert "Select environments" in text and "v0.45.1" in text
        if len(manual) == 1:
            i = ACTIVE.index(manual[0])
            _, token = await click(store, settings, 8001, f"e{1 - i}", token)
            _, token = await click(store, settings, 8002, f"e{i}", token)
        text, token = await click(store, settings, 8003, "go", token)
        for name in ACTIVE:
            assert (f"Current {name}:" in text) == (name in manual)
        if mode == "open":
            assert "Deploy " + manual[0] in text
            await task_releases.callback(settings, store, actor, "c", token)
    else:
        await store.toggle_auto(replace(actor, update_id=8000), settings)
        await task_releases.check_automation(settings, store)
        bot.send_message.return_value = event(801, thread_id=TOPIC).message
        while await deliver_one(bot, store):
            pass
    await rebases.poll(settings, store)
    await verify(store)
    for _ in range(3 + (mode == "supplement")):
        await rebases.poll(settings, store)
    assert site.release_version_passed.await_count and not site.deployed
    site.release_version_passed.return_value = True
    await rebases.poll(settings, store)
    if mode == "supplement" and manual:
        with sqlite3.connect(settings.database_path) as db:
            token, = db.execute("SELECT token FROM release_previews WHERE consumed=0").fetchone()
        await task_releases.callback(settings, store, actor, "c", token)
    await task_releases.check_releases(settings, store)
    assert (await project(store)).state == "MERGED" and not site.deployed
    merge = site.master
    git(site.remote, "tag", "v0.45.1", merge)
    selected = manual or ACTIVE
    if fail:
        site.environments["ru1"].evidence.side_effect = [("FAILED", "deployment-2"), ("RELEASED", "deployment-3")]
    for i, name in enumerate(selected):
        await task_releases.check_releases(settings, store)
        assert site.deployed == [(env, merge) for env in selected[:i + 1]]
        await store.engine.dispose()
        store = await open_store()
        await task_releases.check_releases(settings, store)
        if i + 1 < len(selected):
            item = await project(store)
            assert item.state == "DEPLOYING" and item.busy
            async with store.engine.connect() as conn:
                progress = await release_progress.load(conn, 11)
                assert "Environments: 1/2" in progress.projects[0].steps
    if fail:
        failed = await project(store)
        assert failed.state == "FAILED" and "Retry ru1" in release_runs.markup([failed])
        text, token = await click(store, settings, 8100, "s", str(site.p.selection))
        assert "Already deployed" in text and "Deploy ru1" in text and "Deploy public-site" not in text
        await task_releases.callback(settings, store, actor, "c", token)
        await task_releases.check_releases(settings, store)
        await task_releases.check_releases(settings, store)
        assert site.deployed == [("public-site", merge), ("ru1", merge), ("ru1", merge)]
    result = await project(store)
    assert result.state == "RELEASED" and not result.busy and site.master == merge
    assert all(item["deployment_id"] and item["run_id"] for item in json.loads(result.rollout).values())


@pytest.mark.asyncio
async def test_environment_history(store, settings, monkeypatch):
    catalog = {"ws2": ENTRY}
    monkeypatch.setattr(releases, "load_catalog", lambda *a, **kw: catalog)

    async def history(self, **kwargs):
        return [release(2, A), release(1, B if self.environment == "ru1" else C)]

    monkeypatch.setattr(Deployments, "history", history)
    for command in ("rel", "rollback"):
        text, buttons = await releases.browse(settings, store, actor, catalog, command, ["ws2"])
        assert "Select environment" in text and "ru1" in buttons and "public-site" in buttons
    text, _ = await releases.browse(settings, store, actor, catalog, "rel", ["ws2", "ru1"])
    assert "ru1" in text and B[:7] in text and C[:7] not in text
    for target in ("public-site", "ru1"):
        text, buttons = await releases.browse(settings, store, actor, catalog, "rollback", ["ws2", target, B])
        assert bool(buttons) == (target == "ru1")
    assert "Environment: ru1" in text
    token = json.loads(buttons)["inline_keyboard"][0][0]["callback_data"].split(":")[2]
    monkeypatch.setattr(Deployments, "preflight", AsyncMock(return_value=dict(latest="2", current="2")))
    calls = []

    async def dispatch(self, sha, branch):
        calls.append((self.pipeline, sha, branch))
        return Run("uuid", "https://example.org/run")

    monkeypatch.setattr(Deployments, "dispatch", dispatch)
    await releases.decide(settings, store, actor, token)
    assert calls == [("deploy-ru1", B, "master")]


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ACTIVE)
async def test_unknown_dispatch_survives_restart(store, settings, tmp_path, monkeypatch, open_store, target):
    site = await setup_world(store, settings, tmp_path, monkeypatch, "open")
    _, token = await click(store, settings, 8000, "s", str(site.p.selection))
    _, token = await click(store, settings, 8001, "go", token)
    await task_releases.callback(settings, store, actor, "c", token)
    await rebases.poll(settings, store)
    await verify(store)
    site.release_version_passed.return_value = True
    for _ in range(3):
        await rebases.poll(settings, store)
    await task_releases.check_releases(settings, store)
    git(site.remote, "tag", "v0.45.1", site.master)
    dispatch = AsyncMock(side_effect=TimeoutError)
    if target == "ru1":
        await task_releases.check_releases(settings, store)
        await task_releases.check_releases(settings, store)
    site.environments[target].dispatch = dispatch
    await task_releases.check_releases(settings, store)
    await store.engine.dispose()
    store = await open_store()
    await task_releases.check_releases(settings, store)
    item = await project(store)
    assert item.state == "UNKNOWN" and item.busy
    assert json.loads(item.rollout)[target]["state"] == "UNKNOWN"
    monkeypatch.setattr(reconcile_release, "Deployments", task_releases.Deployments)
    uid = "00000000-0000-4000-8000-000000000001"
    if target == "ru1":
        # The completed site's URL now lives only in the per-environment journal.
        with pytest.raises(Blocked, match="already belongs"):
            await reconcile_release.reconcile(settings, store, item.attempt_id, uid, 1)
    await reconcile_release.reconcile(settings, store, item.attempt_id, uid, 42)
    await task_releases.check_releases(settings, store)
    if target == "public-site":
        await task_releases.check_releases(settings, store)
        await task_releases.check_releases(settings, store)
    result = await project(store)
    assert result.state == "RELEASED" and not result.busy
    assert json.loads(result.rollout)[target]["run_id"] == uid
    assert site.deployed == [(name, site.master) for name in ACTIVE if name != target]
    dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_picker_through_telegram(store, settings, tmp_path, monkeypatch, bot):
    from tests.fixtures import release_event
    from tests.test_releases import reply
    from harn.telegram import handle_update

    site = await setup_world(store, settings, tmp_path, monkeypatch, "open")
    rows = json.loads(release_runs.markup([await project(store)]))["inline_keyboard"]
    from aiogram.types import InlineKeyboardButton
    rows = [[InlineKeyboardButton(**b) for b in line] for line in rows]
    bot.send_message.return_value = event(801, thread_id=TOPIC).message
    button = next(b for line in rows for b in line if "Release ui" in b.text)
    await handle_update(release_event(9000, button.callback_data, rows, topic=TOPIC), settings, store, bot)
    _, rows = await reply(bot, store)
    button = next(b for line in rows for b in line if "✓ public-site" in b.text)
    toggle = release_event(9001, button.callback_data, rows, topic=TOPIC, message_id=801)
    second = next(b for line in rows for b in line if "✓ ru1" in b.text)
    stale = release_event(9002, second.callback_data, rows, topic=TOPIC, message_id=801)
    entered, resume = asyncio.Event(), asyncio.Event()

    async def delay(**kwargs):
        entered.set()
        await resume.wait()

    bot.edit_message_reply_markup.side_effect = delay
    updating = asyncio.create_task(handle_update(toggle, settings, store, bot))
    await asyncio.wait_for(entered.wait(), 3)
    await handle_update(stale, settings, store, bot)
    resume.set()
    await updating
    bot.edit_message_reply_markup.side_effect = None
    edit = bot.edit_message_reply_markup.await_args.kwargs
    assert edit["message_id"] == 801 and bot.send_message.await_count == 1
    old_continue = next(b for line in rows for b in line if b.text == "Continue")
    await handle_update(release_event(9003, old_continue.callback_data, rows, topic=TOPIC, message_id=801),
                        settings, store, bot)
    assert bot.edit_message_reply_markup.await_args.kwargs == edit
    rows = edit["reply_markup"].inline_keyboard
    for update, label, selected in [(9010, "✓ ru1", [False, True]), (9011, "public-site", [True, True]),
                                    (9012, "✓ public-site", [False, True])]:
        button = next(b for line in rows for b in line if b.text == label)
        await handle_update(release_event(update, button.callback_data, rows, topic=TOPIC, message_id=801),
                            settings, store, bot)
        edit = bot.edit_message_reply_markup.await_args.kwargs
        assert edit["message_id"] == 801 and bot.send_message.await_count == 1
        rows = edit["reply_markup"].inline_keyboard
        assert [row[0].text.startswith("✓") for row in rows[:2]] == selected
    button = next(b for line in rows for b in line if b.text == "Continue")
    await handle_update(release_event(9013, button.callback_data, rows, topic=TOPIC, message_id=801), settings, store, bot)
    bot.send_message.return_value = event(802, thread_id=TOPIC).message
    body, rows = await reply(bot, store)
    assert "Current ru1" in body and "Deploy public-site" not in body
    assert rows[0][0].text == "Confirm release" and not site.deployed


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["rel", "rollback"])
async def test_environment_buttons(store, settings, monkeypatch, bot, command):
    from harn.telegram import handle_update
    from tests.fixtures import release_event
    from tests.test_releases import button_named, edited, reply, wait_for_navigation

    catalog = {"ws2": ENTRY}
    monkeypatch.setattr("harn.telegram.load_catalog", lambda *args: catalog)
    monkeypatch.setattr(releases, "load_catalog", lambda *a, **kw: catalog)

    started, resume = asyncio.Event(), asyncio.Event()
    navigation = False

    async def history(self, **kwargs):
        if navigation and command == "rel":
            started.set()
            await resume.wait()
        return [release(2, A), release(1, B if self.environment == "ru1" else C)]

    monkeypatch.setattr(Deployments, "history", history)
    await handle_update(event(1, f"/{command} ws2"), settings, store, bot)
    text, rows = await reply(bot, store)
    assert "Select environment" in text
    button = next(b for row in rows for b in row if b.text == "ru1")
    navigation = True
    await handle_update(release_event(2, button.callback_data, rows, topic=10), settings, store, bot)
    if command == "rel":
        await asyncio.wait_for(started.wait(), 3)
        loading = bot.edit_message_reply_markup.await_args.kwargs["reply_markup"].inline_keyboard
        assert button_named(loading, "⏳").callback_data == button.callback_data
        assert button_named(loading, "ru1") and button_named(loading, "Cancel")
        bot.edit_message_text.assert_not_awaited()
        resume.set()
    await wait_for_navigation(store)
    text, controls = edited(bot) if command == "rel" else await reply(bot, store)
    assert "ru1" in text and B[:7] in text and C[:7] not in text
    assert all(len(b.callback_data.encode()) <= 64 for row in controls for b in row)


@pytest.mark.asyncio
async def test_selected_baseline_change_blocks_confirmation(store, settings, tmp_path, monkeypatch):
    site = await setup_world(store, settings, tmp_path, monkeypatch, "open")
    _, token = await click(store, settings, 8000, "s", str(site.p.selection))
    _, token = await click(store, settings, 8001, "go", token)
    baseline = await site.preflight(site.master)
    site.environments["ru1"].preflight = AsyncMock(return_value=dict(baseline, latest="other"))
    with pytest.raises(Blocked):
        await task_releases.callback(settings, store, actor, "c", token)
    assert not site.deployed and not site.merged and not (await project(store)).busy


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [None, "public-site", "ru1"])
async def test_bootstrap_histories(store, settings, monkeypatch, available):
    catalog = {"ws2": ENTRY}

    async def history(self, **kwargs):
        assert self.environment in ACTIVE
        return [release(1, A)] if self.environment == available else []

    monkeypatch.setattr(Deployments, "history", history)
    overview, _ = await releases.browse(settings, store, actor, catalog, "rel", [])
    assert all(f"ws2 · {name} · " in overview for name in ACTIVE)
    assert ("Untagged deployment" in overview) == bool(available)
    assert ("2026-12-20 00:00:00" in overview) == bool(available)
    assert "Current" not in overview and A[:7] not in overview
    text, buttons = await releases.browse(settings, store, actor, catalog, "rel", ["ws2"])
    assert all(name in buttons for name in ACTIVE)
    assert text.count("No deployments yet.") == (1 if available else 2)
    assert (A[:7] in text) == bool(available)
    assert releases.UNCONFIGURED not in text
    for name in ACTIVE:
        text, controls = await releases.browse(settings, store, actor, catalog, "rel", ["ws2", name])
        assert name in text and "Rollback" not in controls
        assert ("No deployments yet." in text) == (name != available)
        text, controls = await releases.browse(settings, store, actor, catalog, "rollback", ["ws2", name])
        assert not controls
        if name != available:
            assert name in text and "No deployments yet." in text
            with pytest.raises(Blocked, match=f"No successful {name} deployment"):
                await Deployments(versioning.WS2, settings).for_environment(name).preflight(A)
    text, controls = await releases.browse(settings, store, actor, catalog, "rel", ["ws2", "ru2"])
    assert "Select an active environment" in text and not controls
