import json
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncConnection


CHOICE = "CHOICE"
DRAFT = "DRAFT"
AUTO = "AUTO"
EXPLORE = "EXPLORE"
ASK = "PRE_DRAFT_ASK"
LEAVING = "LEAVING_CONVERSATION"
CONVERSATIONS = (EXPLORE, ASK)
LABELS = {DRAFT: "Draft specification", AUTO: "Auto", EXPLORE: "Explore", ASK: "Ask"}
CHOOSE = "Choose Explore or Ask."


def keyboard(token: str, *, draft_only: bool = False, offer_auto: bool = False) -> str:
    choices = (DRAFT, AUTO) if offer_auto else (DRAFT,) if draft_only else CONVERSATIONS
    return json.dumps({"inline_keyboard": [[
        {"text": LABELS[choice], "callback_data": f"start:{token}:{choice}"} for choice in choices
    ]]})


async def refresh_pending_choosers(conn: AsyncConnection) -> None:
    kinds = (("processed_updates", "task_id", "update_id", ""),
             ("draft_events JOIN draft_runs USING(run_id)", "draft_runs.task_id", "draft_events.id", "AND kind='chooser'"))
    for source, task, key, condition in kinds:
        rows = (await conn.exec_driver_sql(f"""
            SELECT {key} AS event_id,reply,start_token FROM {source} JOIN tasks ON tasks.id={task}
            WHERE start_mode='CHOICE' AND start_token IS NOT NULL AND next_attempt_at IS NOT NULL
              AND markup LIKE '%start:'||start_token||':DRAFT%' {condition}
        """)).all()
        for row in rows:
            await conn.exec_driver_sql(f"UPDATE {source.split()[0]} SET markup=?,reply=? WHERE {key}=?",
                                       (keyboard(row.start_token), row.reply.replace(
                                           "Choose Draft specification, Explore first, or Ask.", CHOOSE), row.event_id))


async def task_in_topic(conn: AsyncConnection, chat_id: int, thread_id: int):
    return (await conn.exec_driver_sql("""
        SELECT id, state, start_mode, start_token, sources_ready
        FROM tasks WHERE chat_id = ? AND thread_id = ?
    """, (chat_id, thread_id))).first()


async def pending(conn: AsyncConnection, task_id: int) -> bool:
    return bool((await conn.exec_driver_sql("""
        SELECT 1 FROM draft_runs WHERE task_id = ? AND stage IN ('EXPLORE','PRE_DRAFT_ASK')
        AND state IN ('queued','reserved','launched') LIMIT 1
    """, (task_id,))).scalar())


async def enqueue(conn: AsyncConnection, task_id: int, mode: str,
                  text: str | None = None, message_id: int | None = None) -> bool:
    await conn.exec_driver_sql("INSERT INTO draft_sessions(task_id) VALUES (?) ON CONFLICT DO NOTHING", (task_id,))
    inserted = await conn.exec_driver_sql("""
        INSERT INTO draft_runs(run_id, task_id, input, state, stage, reply_to)
        SELECT ?, t.id, COALESCE(?, t.description), 'queued', ?, ?
        FROM tasks t JOIN draft_sessions s ON s.task_id = t.id
        WHERE t.id = ? AND (? IS NOT NULL OR ? = 'EXPLORE' OR s.thread_id IS NULL)
    """, (uuid4().hex, text, mode, message_id, task_id, text, mode))
    return bool(inserted.rowcount)


async def choose_again(conn: AsyncConnection, task_id: int) -> str:
    token = uuid4().hex
    await conn.exec_driver_sql("""
        UPDATE tasks SET state = 'NEW', start_mode = ?, start_token = ?, latest_failure = NULL WHERE id = ?
    """, (CHOICE, token, task_id))
    return keyboard(token)


async def queue_preparation(conn: AsyncConnection, task_id: int, mode: str, *, ready: bool = False) -> None:
    await conn.exec_driver_sql("""
        UPDATE tasks SET state = ?, start_mode = ?, start_token = NULL, latest_failure = NULL WHERE id = ?
    """, (mode if ready else "NEW", mode, task_id))
