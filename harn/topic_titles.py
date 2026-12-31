import asyncio
import re
from collections.abc import Awaitable, Callable
from time import time

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import release_progress, status, task_topics
from .display_state import display_sql


TITLE_LIMIT = 128
CHECK_TIMEOUT = 10
CHECK_WORKERS = 3
SHORT = {
    "Explore preparation": "Expl", "Ask preparation": "Ask", "EXPLORE": "Talk",
    "PRE_DRAFT_ASK": "QandA", "LEAVING_CONVERSATION": "Exit", "WAITING_CLARIFICATION": "Clar",
    "WAITING_APPROVAL": "Appr", "IMPLEMENTING": "Build", "VERIFYING": "Verif",
    "PUBLISHING": "Publ", "IMPLEMENTED": "Impl", "RELEASED": "Rlsd", "CLEANING_UP": "Clean",
    "DECLINED": "Decl", "FAILED": "Fail", "FAILED_IMPLEMENTATION": "IFail",
    "FAILED_VERIFICATION": "VFail", "FAILED_PUBLICATION": "PFail",
}


async def migrate(conn: AsyncConnection) -> None:
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS topic_titles (
            chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
            base_title TEXT, message_id INTEGER NOT NULL DEFAULT 0,
            applied_state TEXT, failed INTEGER NOT NULL DEFAULT 0,
            next_attempt_at INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(chat_id, thread_id)
        )
    """)
    columns = {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(topic_titles)")}
    if "checked_at" not in columns:
        await conn.exec_driver_sql("ALTER TABLE topic_titles ADD COLUMN checked_at INTEGER NOT NULL DEFAULT 0")
    if "applied_label" not in columns:
        await conn.exec_driver_sql("ALTER TABLE topic_titles ADD COLUMN applied_label TEXT")
        await conn.exec_driver_sql(f"""
            INSERT OR IGNORE INTO topic_titles(chat_id,thread_id,applied_state)
            SELECT chat_id,thread_id,{display_sql('state', 'start_mode')} FROM tasks WHERE thread_id>1
        """)


async def observe(engine: AsyncEngine, chat_id: int, thread_id: int, message_id: int, name: str) -> None:
    async with engine.begin() as conn:
        task_id = (await conn.exec_driver_sql(
            "SELECT id FROM tasks WHERE chat_id = ? AND thread_id = ?", (chat_id, thread_id),
        )).scalar_one_or_none()
        if task_id is not None:
            name = re.sub(rf"^\[(?:[A-Z_]+|[A-Za-z]{{3,5}}|Explore preparation|Ask preparation)\] #{task_id} · ", "", name, count=1)
        await conn.exec_driver_sql("""
            INSERT INTO topic_titles(chat_id, thread_id, base_title, message_id) VALUES (?, ?, ?, ?)
            ON CONFLICT(chat_id, thread_id) DO UPDATE SET
                base_title = excluded.base_title, message_id = excluded.message_id,
                applied_state = NULL, applied_label = NULL, next_attempt_at = 0
            WHERE excluded.message_id > topic_titles.message_id
        """, (chat_id, thread_id, name, message_id))


def render(state: str, task_id: int, name: str | None) -> str:
    prefix = f"[{state}] #{task_id} · "
    budget = TITLE_LIMIT - len(prefix)
    suffix = (name or "Task").encode("utf-16-le")[:budget * 2].decode("utf-16-le", errors="ignore")
    return prefix + suffix


async def sync_one(engine: AsyncEngine, chat_id: int,
                   edit_title: Callable[[int, int, str], Awaitable[int | None]],
                   *, task_id: int | None = None) -> bool:
    """A targeted check also probes a title already applied in this task state."""
    async with engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        rows = (await conn.exec_driver_sql(f"""
            SELECT t.id, t.thread_id, t.state, {display_sql('t.state', 'task.start_mode')} AS display_state,
                   p.base_title, p.applied_state, p.applied_label, p.failed, coalesce(p.message_id, 0) AS message_id
            FROM task_topics t JOIN tasks task ON task.id=t.id
            LEFT JOIN topic_titles p ON p.chat_id=t.chat_id AND p.thread_id=t.thread_id
            WHERE t.chat_id=? AND t.thread_id>1 AND NOT t.missing
              AND ((? IS NULL AND coalesce(p.next_attempt_at, 0)<=? AND
                    (p.failed OR p.applied_state IS NOT display_state OR t.state IN ('IMPLEMENTED','RELEASED','CLEANING_UP')))
                   OR (t.id=? AND NOT t.complete))
            ORDER BY coalesce(p.next_attempt_at, 0), t.id
        """, (chat_id, task_id, int(time()), task_id))).all()
        for row in rows:
            state = row.display_state
            label = SHORT.get(state, state)
            if row.state in {"IMPLEMENTED", "RELEASED", "CLEANING_UP", "DONE"}:
                progress = await release_progress.load(conn, row.id)
                if progress and progress.headline not in {"complete", "pending"}:
                    state = "release:" + progress.headline
                    label = release_progress.HEADLINES[progress.headline][0]
            if task_id is not None or row.failed or row.applied_state != state:
                if state == row.applied_state:
                    label = row.applied_label or (label if state.startswith("release:") else state)
                break
        else:
            return False
        await conn.exec_driver_sql("""
            INSERT OR IGNORE INTO topic_titles(chat_id, thread_id) VALUES (?, ?)
        """, (chat_id, row.thread_id))

    delay = await edit_title(chat_id, row.thread_id, render(label, row.id, row.base_title))
    async with engine.begin() as conn:
        if delay is None:
            await task_topics.mark_missing(conn, chat_id, row.thread_id)
        else:
            await conn.exec_driver_sql("""
                UPDATE topic_titles SET applied_state=?, applied_label=?, failed=?, next_attempt_at=?, checked_at=?
                WHERE chat_id=? AND thread_id=? AND message_id=?
                  AND NOT EXISTS (SELECT 1 FROM missing_topics WHERE chat_id=? AND thread_id=?)
            """, (state, label, bool(delay), int(time()) + delay if delay else 0, int(time()),
                  chat_id, row.thread_id, row.message_id, chat_id, row.thread_id))
    return True


async def request_status(store, incoming):
    # The polling loop can acknowledge the command as soon as the request is durable.
    async with store.engine.begin() as conn:
        if await store.save_topic_update(conn, incoming):
            await conn.exec_driver_sql("INSERT INTO forum_checks(update_id,chat_id) VALUES(?,?)",
                                       (incoming.update_id, incoming.chat_id))


async def refresh_status(store, chat_id, edit_title):
    """The single title worker shares one bounded scan across pending General requests."""
    async with store.engine.connect() as conn:
        if not (await conn.exec_driver_sql("SELECT 1 FROM forum_checks WHERE chat_id=? LIMIT 1",
                                          (chat_id,))).first():
            return False
        ids = iter((await conn.exec_driver_sql("""
            SELECT t.id FROM task_topics t LEFT JOIN topic_titles p USING(chat_id,thread_id)
            WHERE t.chat_id=? AND t.thread_id>1 AND NOT t.missing AND NOT t.complete
            ORDER BY coalesce(p.checked_at,0), t.id
        """, (chat_id,))).scalars().all())

    async def check():
        for task_id in ids:
            await sync_one(store.engine, chat_id, edit_title, task_id=task_id)

    warning = ""
    try:
        async with asyncio.timeout(CHECK_TIMEOUT):
            await asyncio.gather(*(check() for _ in range(CHECK_WORKERS)))
    except TimeoutError:
        warning = "\nTopic check incomplete. Use /status again for updated results."
    reply = await status.forum_status(store.engine, store.health, chat_id)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("""
            UPDATE processed_updates SET reply=?, next_attempt_at=0 WHERE update_id IN
                (SELECT update_id FROM forum_checks WHERE chat_id=?)
        """, (reply + warning, chat_id))
        await conn.exec_driver_sql("DELETE FROM forum_checks WHERE chat_id=?", (chat_id,))
    return True
