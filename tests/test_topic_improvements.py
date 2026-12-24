import json
from time import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from harn.cleanup import cleanup_one
from harn.review import paginate
from harn.telegram import deliver_one, handle_update
from harn.turns import session_context
from tests.fixtures import approval_event, event, select_draft


pytestmark = pytest.mark.asyncio


async def test_confirmation_general_cancel_expiry_and_restart(settings, store, open_store, bot):
    general = dict(thread_id=None, is_topic=False)
    await handle_update(event(10, '/clearchat', **general), settings, store, bot)
    assert not await cleanup_one(bot, store)
    await deliver_one(bot, store)
    keyboard = bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard[0]
    assert [x.text for x in keyboard] == ['Confirm', 'Cancel']
    await handle_update(approval_event(11, keyboard[0].callback_data, message_id=800, topic=None, actor=8), settings, store, bot)
    assert not await cleanup_one(bot, store)
    await store.engine.dispose()
    store = await open_store()
    await handle_update(event(12, '/help', message_id=12, **general), settings, store, bot)
    await handle_update(approval_event(13, keyboard[1].callback_data, message_id=800, topic=None), settings, store, bot)
    assert await cleanup_one(bot, store)  # Retire prompt.
    assert not await cleanup_one(bot, store)
    bot.delete_messages.assert_not_awaited()
    await handle_update(event(20, '/clearchat', **general), settings, store, bot)
    # Deliver the earlier help and then the new prompt.
    while await deliver_one(bot, store):
        pass
    with patch('harn.storage.time', return_value=int(time()) + 601):
        assert await cleanup_one(bot, store)
        await handle_update(approval_event(21, 'clear:20:yes', message_id=800, topic=None), settings, store, bot)
    assert not await cleanup_one(bot, store)
    bot.delete_messages.assert_not_awaited()


async def test_confirm_cutoff_and_notes_toggle(settings, store, bot, catalog):
    await handle_update(event(1, '/notes'), settings, store, bot)
    await handle_update(event(2, 'rEpOs: api\nIgnored'), settings, store, bot)
    assert await store.task(-42, 10) is None
    await handle_update(event(1, '/notes'), settings, store, bot)
    assert await store.notes_mode(-42, 10)
    await handle_update(event(3, '/notes'), settings, store, bot)
    await handle_update(event(2, 'repos: api\nIgnored'), settings, store, bot)
    assert await store.task(-42, 10) is None
    await handle_update(event(4, 'repos: api\nAccepted'), settings, store, bot)
    assert await store.task(-42, 10)
    while await deliver_one(bot, store):
        pass
    await handle_update(event(100, '/clearchat', message_id=100), settings, store, bot)
    await deliver_one(bot, store)
    data = bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard[0][0].callback_data
    await handle_update(event(101, None, message_id=101), settings, store, bot)
    await handle_update(approval_event(102, data, message_id=800, topic=10), settings, store, bot)
    await handle_update(approval_event(102, data, message_id=800, topic=10), settings, store, bot)
    while await cleanup_one(bot, store):
        pass
    deleted = [n for call in bot.delete_messages.await_args_list for n in call.kwargs['message_ids']]
    assert 100 in deleted and 101 not in deleted


async def test_paragraph_pagination_and_unicode():
    text = 'first paragraph\n\nsecond paragraph\n\n' + '😀' * 80 + '\n\nlast'
    pages = paginate(text, 50)
    assert ''.join(pages) == text
    assert pages[0] == 'first paragraph\n\nsecond paragraph\n\n'
    assert all(len(p.encode('utf-16-le')) // 2 <= 50 for p in pages)
    assert paginate('first\r\n\r\nsecond', 10) == ['first\r\n\r\n', 'second']
    assert paginate('one two three\n\nnext', 13) == ['one two three', '\n\nnext']


async def test_rollout_context_uses_current_turn_only(settings, tmp_path):
    settings.workspace_root = tmp_path
    thread = '12345678-1234-1234-1234-123456789abc'
    folder = tmp_path / '1' / '.codex/sessions/2026/12/22'
    folder.mkdir(parents=True)
    path = folder / f'rollout-test-{thread}.jsonl'
    now = int(time())
    def row(payload):
        return json.dumps({'type': 'event_msg', 'payload': payload}) + '\n'
    path.write_text(row({'type': 'task_started', 'started_at': now}) + row({'type': 'token_count', 'info': {'last_token_usage': {'total_tokens': 40000}, 'total_token_usage': {'total_tokens': 900000}, 'model_context_window': 200000}}))
    run = SimpleNamespace(task_id=1, deadline=now+1800)
    assert session_context(settings, run, thread) == 20
    path.write_text(path.read_text() + row({'type': 'task_started', 'started_at': now+2}))
    assert session_context(settings, run, thread) is None


async def test_context_report_is_durable_and_deduplicated(settings, store, open_store, bot, catalog):
    from harn.draft_runs import DraftQueue

    await handle_update(event(1), settings, store)
    await select_draft(store, 10)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 600)
    await queue.launched(run)
    await queue.observe_context(run, 20)
    await queue.finish(run, result={'questions': ['What scope?']})
    await queue.finish(run, result={'questions': ['What scope?']})
    await store.engine.dispose()
    store = await open_store()
    while await deliver_one(bot, store):
        pass
    texts = [call.kwargs['text'] for call in bot.send_message.await_args_list]
    assert not any(text.startswith('Context window') for text in texts)
    assert sum(text.startswith('What scope?') and text.endswith('Context window occupied: 20%.') for text in texts) == 1


@pytest.mark.parametrize("delivered", [False, True])
async def test_upgrade_folds_legacy_pending_context_into_pending_content(settings, store, open_store, bot, catalog,
                                                                         delivered):
    from harn.draft_runs import DraftQueue

    await handle_update(event(1), settings, store)
    await select_draft(store, 10)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 600)
    await queue.finish(run, error="Incomplete result")
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("""
            UPDATE draft_events SET reply='Incomplete result', message_id=?, next_attempt_at=? WHERE run_id=?
        """, (801 if delivered else None, None if delivered else 0, run.run_id))
        await conn.exec_driver_sql("""
            INSERT INTO draft_events(run_id,kind,reply) VALUES(?,'context','Context window occupancy: unavailable.')
        """, (run.run_id,))
    await store.engine.dispose()
    store = await open_store()
    while await deliver_one(bot, store):
        pass
    texts = [call.kwargs["text"] for call in bot.send_message.await_args_list]
    assert not any(text.startswith("Context window") for text in texts)
    assert ("Incomplete result\n\nContext window occupancy: unavailable." in texts) != delivered


async def test_confirmation_and_cancellation_race(settings, store, bot):
    import asyncio
    from harn.intake import IncomingMessage

    await handle_update(event(30, '/clearchat'), settings, store, bot)
    await deliver_one(bot, store)
    results = await asyncio.gather(
        store.resolve_cleanup(IncomingMessage(31, -42, 10, 7, ''), 30, 'yes', 800),
        store.resolve_cleanup(IncomingMessage(32, -42, 10, 7, ''), 30, 'no', 800),
    )
    assert sum(result in ('Cleanup confirmed.', 'Cleanup cancelled.') for result in results) == 1
    async with store.engine.connect() as conn:
        count = (await conn.exec_driver_sql('SELECT count(*) FROM cleanups')).scalar_one()
    assert count == int('Cleanup confirmed.' in results)
