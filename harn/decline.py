import fcntl
from contextlib import contextmanager

from .release_runs import free
from .status import ACTIVE_STATES


DECLINABLE = (*ACTIVE_STATES, "IMPLEMENTED")
DELETE_HINT = "Use /decline in the task topic to stop work, then try /delete once it has stopped."


@contextmanager
def work_guard(database, task_id):
    with database.with_name(f"{database.name}.task-{task_id}.work.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


async def permitted(conn, task_id, state):
    if state not in DECLINABLE:
        return False
    return not (await conn.exec_driver_sql("""
        SELECT EXISTS (SELECT 1 FROM release_attempts WHERE task_id=? AND
            (state!='FAILED' OR merge_sha IS NOT NULL OR deployment_id IS NOT NULL))
        OR EXISTS (SELECT 1 FROM rebases r JOIN service_claims c ON c.owner=r.token
            JOIN release_previews p USING (token) WHERE r.task_id=? AND json_extract(p.snapshot,'$.action')!='rebase')
        OR EXISTS (SELECT 1 FROM finalization_steps WHERE task_id=?)
        OR EXISTS (SELECT 1 FROM artifact_jobs WHERE task_id=?)
    """, (task_id,) * 4)).scalar_one()


async def draining(conn, task_id):
    return bool((await conn.exec_driver_sql("""
        SELECT EXISTS (SELECT 1 FROM draft_runs WHERE task_id=? AND NOT cleaned)
        OR EXISTS (SELECT 1 FROM verification_runs JOIN verification_requests USING (implementation_id)
                   WHERE task_id=? AND NOT cleaned)
        OR EXISTS (SELECT 1 FROM publication_batches WHERE task_id=? AND state='active')
        OR EXISTS (SELECT 1 FROM rebases r WHERE r.task_id=? AND (NOT r.cleaned
            OR EXISTS (SELECT 1 FROM rebase_turns q WHERE q.token=r.token AND NOT q.cleaned)
            OR EXISTS (SELECT 1 FROM rebase_checks c WHERE c.token=r.token AND NOT c.cleaned)))
    """, (task_id,) * 4)).scalar_one())


async def stop(store, message):
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        task = (await conn.exec_driver_sql("""
            SELECT id,state FROM task_topics WHERE chat_id=? AND thread_id=? AND thread_id>1 AND NOT missing
        """, (message.chat_id, message.thread_id))).first()
        if not task:
            await store.save_topic_update(conn, message, "Use /decline in the original topic of a registered task.")
            return
        task_id = task.id
        if not await permitted(conn, task_id, task.state):
            reply = (f"Task #{task_id} is already DECLINED." if task.state == "DECLINED" else
                     f"Task #{task_id} cannot be declined. Only unfinished pre-release work can be stopped.")
            await store.save_topic_update(conn, message, reply, task_id=task_id)
            return
        reply = (f"Task #{task_id} · DECLINED. No further task work will start. "
                 "Use /delete after any outstanding work stops; decline does not undo completed work.")
        if not await store.save_topic_update(conn, message, reply, task_id=task_id):
            return
        await conn.exec_driver_sql("UPDATE tasks SET state='DECLINED',start_token=NULL WHERE id=?", (task_id,))
        await conn.exec_driver_sql("UPDATE topic_modes SET ask=0 WHERE chat_id=? AND thread_id=?",
                                   (message.chat_id, message.thread_id))
        await conn.exec_driver_sql("UPDATE release_previews SET consumed=1 WHERE task_id=? AND NOT consumed", (task_id,))
        await conn.exec_driver_sql("DELETE FROM artifact_prompts WHERE task_id=?", (task_id,))
        await conn.exec_driver_sql("""
            UPDATE draft_events SET next_attempt_at=NULL WHERE run_id IN (SELECT run_id FROM draft_runs WHERE task_id=?)
                AND kind IN ('question','card','summary','chooser')
        """, (task_id,))
        cards = await conn.exec_driver_sql("""
            SELECT e.run_id FROM draft_events e JOIN draft_runs r USING (run_id)
            WHERE r.task_id=? AND e.kind='card' AND e.message_id IS NOT NULL
        """, (task_id,))
        for card in cards:
            await store.retire_button(conn, card.run_id)
        await conn.exec_driver_sql("""
            UPDATE draft_runs SET cleaned=CASE WHEN state='queued' THEN 1 ELSE cleaned END,
                state='failed',error='Task declined.' WHERE task_id=? AND state IN ('queued','reserved','launched')
        """, (task_id,))
        await conn.exec_driver_sql("""
            UPDATE verification_runs SET state='failed',reason='Task declined.'
            WHERE implementation_id IN (SELECT implementation_id FROM verification_requests WHERE task_id=?)
                AND state IN ('reserved','launched')
        """, (task_id,))
        await conn.exec_driver_sql("""
            UPDATE verification_requests SET state='superseded' WHERE task_id=? AND state='queued'
        """, (task_id,))
        await conn.exec_driver_sql("""
            UPDATE publication_batches SET state='cancelled' WHERE task_id=? AND state='queued'
        """, (task_id,))
        cancelled = await conn.exec_driver_sql("""
            UPDATE rebases SET phase='CANCELLED',reason='Task declined.' WHERE task_id=?
                AND phase NOT IN ('FAILED','DONE','CANCELLED','PUSHING','UNKNOWN') RETURNING token
        """, (task_id,))
        for row in cancelled:
            await free(conn, row.token)
            await conn.exec_driver_sql("""
                UPDATE release_events SET next_attempt_at=NULL WHERE event_key IN
                    (SELECT 'question:'||run_id FROM rebase_turns WHERE token=?)
            """, (row.token,))
            await conn.exec_driver_sql("""
                UPDATE rebase_turns SET cleaned=CASE WHEN state='queued' THEN 1 ELSE cleaned END,state='finished'
                WHERE token=? AND state IN ('queued','reserved','launched')
            """, (row.token,))
            await conn.exec_driver_sql("""
                UPDATE rebase_checks SET cleaned=CASE WHEN state='queued' THEN 1 ELSE cleaned END,
                    state='failed',reason='Task declined.' WHERE token=? AND state IN ('queued','reserved','launched')
            """, (row.token,))
