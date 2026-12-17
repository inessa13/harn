from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from .intake import IncomingMessage


@dataclass(frozen=True)
class PendingReply:
    update_id: int
    chat_id: int
    thread_id: int
    text: str


class Store:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    @classmethod
    async def open(cls, path: Path) -> Store:
        path.parent.mkdir(parents=True, exist_ok=True)
        engine = create_async_engine(URL.create("sqlite+aiosqlite", database=str(path)))
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS tasks (
                        id INTEGER PRIMARY KEY,
                        chat_id INTEGER NOT NULL,
                        thread_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        state TEXT NOT NULL,
                        description TEXT NOT NULL,
                        projects TEXT NOT NULL,
                        UNIQUE(chat_id, thread_id)
                    )
                """)
                # Эта же запись служит очередью ответа для обработанного update.
                await conn.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS processed_updates (
                        update_id INTEGER PRIMARY KEY,
                        task_id INTEGER REFERENCES tasks(id),
                        chat_id INTEGER NOT NULL,
                        thread_id INTEGER NOT NULL,
                        reply TEXT NOT NULL,
                        next_attempt_at INTEGER DEFAULT 0
                    )
                """)
                await conn.exec_driver_sql("""
                    CREATE INDEX IF NOT EXISTS pending_replies ON processed_updates(next_attempt_at)
                    WHERE next_attempt_at IS NOT NULL
                """)
        except BaseException:
            await engine.dispose()
            raise
        return cls(engine)

    async def register(
        self, message: IncomingMessage, description: str, projects: dict[str, str]
    ) -> int | None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            existing = await conn.exec_driver_sql(
                "SELECT task_id FROM processed_updates WHERE update_id = ?",
                (message.update_id,),
            )
            if row := existing.first():
                return row.task_id

            await conn.exec_driver_sql(
                """
                INSERT INTO tasks (chat_id, thread_id, user_id, state, description, projects)
                VALUES (?, ?, ?, 'NEW', ?, ?)
                ON CONFLICT(chat_id, thread_id) DO NOTHING
            """,
                (
                    message.chat_id,
                    message.thread_id,
                    message.user_id,
                    description,
                    json.dumps(projects, ensure_ascii=False),
                ),
            )
            result = await conn.exec_driver_sql(
                "SELECT id FROM tasks WHERE chat_id = ? AND thread_id = ?",
                (message.chat_id, message.thread_id),
            )
            task_id = result.scalar_one()
            await conn.exec_driver_sql(
                """
                INSERT INTO processed_updates (update_id, task_id, chat_id, thread_id, reply)
                VALUES (?, ?, ?, ?, ?)
            """,
                (
                    message.update_id,
                    task_id,
                    message.chat_id,
                    message.thread_id,
                    f"Задача №{task_id} зарегистрирована.",
                ),
            )
            return task_id

    async def was_processed(self, update_id: int) -> bool:
        async with self.engine.connect() as conn:
            result = await conn.exec_driver_sql(
                "SELECT 1 FROM processed_updates WHERE update_id = ?",
                (update_id,),
            )
            return result.first() is not None

    async def reject(self, message: IncomingMessage, reason: str) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql(
                """
                INSERT INTO processed_updates (update_id, chat_id, thread_id, reply)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(update_id) DO NOTHING
            """,
                (message.update_id, message.chat_id, message.thread_id, reason),
            )

    async def next_reply(self, now: int) -> PendingReply | None:
        async with self.engine.connect() as conn:
            result = await conn.exec_driver_sql(
                """
                SELECT update_id, chat_id, thread_id, reply FROM processed_updates
                WHERE next_attempt_at <= ?
                ORDER BY next_attempt_at, update_id LIMIT 1
            """,
                (now,),
            )
            row = result.first()
            return PendingReply(*row) if row else None

    async def set_next_attempt(self, update_id: int, timestamp: int | None) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql(
                "UPDATE processed_updates SET next_attempt_at = ? WHERE update_id = ?",
                (timestamp, update_id),
            )
