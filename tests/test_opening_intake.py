import asyncio
from threading import Barrier
from types import SimpleNamespace

import pytest

from harn import opening_intake, start_modes
from harn.telegram import handle_update
from tests.fixtures import CATALOG, event


pytestmark = pytest.mark.asyncio


@pytest.fixture
def clock(monkeypatch, catalog):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(opening_intake, "time", lambda: clock.now)
    monkeypatch.setattr(opening_intake, "load_catalog", catalog)
    return clock


def title(number, name):
    return event(number, None, forum_topic_edited={"name": name})


async def replies(store):
    async with store.engine.connect() as conn:
        rows = await conn.exec_driver_sql("SELECT update_id,reply FROM processed_updates WHERE reply!='' ORDER BY update_id")
        return dict(rows.all())


async def test_opening_batch_is_ordered_durable_and_routes_later_text(settings, store, open_store, catalog, clock):
    settings.allowed_user_ids = frozenset({7, 8})
    await handle_update(title(10, "api, UI: Fix checkout"), settings, store)
    await handle_update(event(11, "  "), settings, store)
    assert not await opening_intake.finalize_one(store, settings)
    assert not await store.task(-42, 10)
    assert not await replies(store)

    first_received = event(20, "Second\nparagraph", message_id=18, user_id=8, forward_origin={
        "type": "hidden_user", "date": 100, "sender_user_name": "Original sender",
    })
    await handle_update(first_received, settings, store)
    clock.now = 102.5
    await handle_update(title(21, "all: A rename does not change scope"), settings, store)
    await handle_update(event(22, "First paragraph", message_id=17), settings, store)
    await store.engine.dispose()
    store = await open_store()
    clock.now = 105.4
    await handle_update(first_received, settings, store)
    await handle_update(first_received.model_copy(update={"update_id": 23}), settings, store)
    await handle_update(event(24, "Unauthorized", user_id=9), settings, store)
    await handle_update(event(25, "As a chat", sender_chat={"id": -42, "type": "supergroup"}), settings, store)
    await handle_update(event(26, None), settings, store)
    await handle_update(event(27, "/help"), settings, store)
    assert not await opening_intake.finalize_one(store, settings)
    clock.now = 105.5
    assert await opening_intake.finalize_one(store, settings)
    task = await store.task(-42, 10)
    assert task.state == "NEW" and task.description == "Fix checkout\nFirst paragraph\nSecond\nparagraph"
    assert task.projects == {alias: CATALOG[alias]["url"] for alias in ("api", "ui")}
    assert [key for key, text in (await replies(store)).items() if "registered." in text] == [22]
    await handle_update(first_received, settings, store)
    await handle_update(event(28, "More task context"), settings, store)
    assert (await replies(store))[28] == f"Task #{task.id} is already registered. {start_modes.CHOOSE}"
    assert await store.task(-42, 10) == task


async def test_notes_discard_opening_and_all_scope_is_frozen(settings, store, catalog, clock):
    await handle_update(title(10, "ALL: Coordinate fixes"), settings, store)
    await handle_update(event(11, "Discard me"), settings, store)
    await handle_update(event(12, "/notes"), settings, store)
    clock.now += 4
    await handle_update(event(13, "Ignore me"), settings, store)
    assert not await opening_intake.finalize_one(store, settings)
    await handle_update(event(14, "/notes"), settings, store)
    await handle_update(event(11, "Discard me"), settings, store)
    await handle_update(event(15, "Keep me"), settings, store)
    clock.now += 3
    catalog.return_value = dict(CATALOG, unsafe={"url": "https://user:secret@github.com/example/private"})
    assert await opening_intake.finalize_one(store, settings)
    catalog.return_value["later"] = {"url": "https://github.com/example/later"}
    task = await store.task(-42, 10)
    assert task.description == "Coordinate fixes\nKeep me" and set(task.projects) == {"api", "ui"}
    assert "Skipped projects without usable URLs: local, unsafe." in (await replies(store))[15]


@pytest.mark.parametrize("selector,reason", [("all", "Skipped projects without usable URLs: local"),
                                             ("All, local", "must stand alone"), ("local", "has no URL")])
async def test_rejected_openings_leave_topic_available(settings, store, clock, catalog, selector, reason):
    catalog.return_value = {"local": {}}
    await handle_update(title(10, f"{selector}: Fix"), settings, store)
    await handle_update(event(11, "Context"), settings, store)
    clock.now += 3
    assert await opening_intake.finalize_one(store, settings)
    assert not await store.task(-42, 10)
    assert reason in (await replies(store))[11]


async def test_unrecognized_title_uses_concurrent_message_registration(settings, store, clock, catalog):
    await handle_update(title(10, "Unrelated: Notes"), settings, store)
    started = Barrier(2, timeout=3)

    def load(_):
        started.wait()
        return CATALOG

    catalog.side_effect = load
    await asyncio.gather(handle_update(event(11, "api: Original"), settings, store),
                         handle_update(event(12, "repos: ui\nAlternative"), settings, store))
    task = await store.task(-42, 10)
    assert task.description in {"Original", "Alternative"}
    assert all(f"Task #{task.id} registered." in text for text in (await replies(store)).values())
    assert set(await replies(store)) == {11, 12}
    assert not await opening_intake.finalize_one(store, settings)


async def test_requests_in_one_telegram_poll_reference_the_same_topic_task(settings, store, clock):
    await handle_update(event(11, "api: First request"), settings, store)
    await handle_update(event(12, "ui: Second request"), settings, store)
    task = await store.task(-42, 10)
    assert task.description == "First request" and set(task.projects) == {"api"}
    assert all(f"Task #{task.id}" in text for text in (await replies(store)).values())
    assert set(await replies(store)) == {11, 12}
