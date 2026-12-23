import re
from collections.abc import Awaitable, Callable
from time import time

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine


TITLE_LIMIT = 128


async def migrate(conn: AsyncConnection) -> None:
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS topic_titles (
            chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
            base_title TEXT, message_id INTEGER NOT NULL DEFAULT 0,
            applied_state TEXT, failed INTEGER NOT NULL DEFAULT 0,
            next_attempt_at INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(chat_id, thread_id)
        )
    """)


async def observe(engine: AsyncEngine, chat_id: int, thread_id: int, message_id: int, name: str) -> None:
    async with engine.begin() as conn:
        task_id = (await conn.exec_driver_sql(
            "SELECT id FROM tasks WHERE chat_id = ? AND thread_id = ?", (chat_id, thread_id),
        )).scalar_one_or_none()
        if task_id is not None:
            name = re.sub(rf"^\[[A-Z_]+\] #{task_id} · ", "", name, count=1)
        await conn.exec_driver_sql("""
            INSERT INTO topic_titles(chat_id, thread_id, base_title, message_id) VALUES (?, ?, ?, ?)
            ON CONFLICT(chat_id, thread_id) DO UPDATE SET
                base_title = excluded.base_title, message_id = excluded.message_id,
                applied_state = NULL, next_attempt_at = 0
            WHERE excluded.message_id > topic_titles.message_id
        """, (chat_id, thread_id, name, message_id))


def render(state: str, task_id: int, name: str | None) -> str:
    prefix = f"[{state}] #{task_id} · "
    budget = TITLE_LIMIT - len(prefix)
    suffix = (name or "Task").encode("utf-16-le")[:budget * 2].decode("utf-16-le", errors="ignore")
    return prefix + suffix


async def sync_one(engine: AsyncEngine, chat_id: int,
                   edit_title: Callable[[int, int, str], Awaitable[int]]) -> bool:
    async with engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        row = (await conn.exec_driver_sql("""
            SELECT t.id, t.thread_id, t.state, p.base_title, coalesce(p.message_id, 0) AS message_id
            FROM tasks t LEFT JOIN topic_titles p USING (chat_id, thread_id)
            WHERE t.chat_id = ? AND t.thread_id > 1 AND p.applied_state IS NOT t.state
              AND coalesce(p.next_attempt_at, 0) <= ?
            ORDER BY coalesce(p.next_attempt_at, 0), t.id LIMIT 1
        """, (chat_id, int(time())))).one_or_none()
        if row is None:
            return False
        await conn.exec_driver_sql("""
            INSERT INTO topic_titles(chat_id, thread_id) VALUES (?, ?)
            ON CONFLICT(chat_id, thread_id) DO UPDATE SET applied_state = NULL
        """, (chat_id, row.thread_id))

    delay = await edit_title(chat_id, row.thread_id, render(row.state, row.id, row.base_title))

    async with engine.begin() as conn:
        await conn.exec_driver_sql("""
            UPDATE topic_titles SET applied_state = ?, failed = ?, next_attempt_at = ?
            WHERE chat_id = ? AND thread_id = ? AND message_id = ?
        """, (None if delay else row.state, bool(delay), int(time()) + delay if delay else 0,
              chat_id, row.thread_id, row.message_id))
    return True
