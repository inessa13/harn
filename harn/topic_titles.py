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
TITLE_STATES = {
    "NEW": "NEW", "PREPARING": "Prep", "Explore preparation": "ExpP",
    "Ask preparation": "AskP", "EXPLORE": "Expl", "PRE_DRAFT_ASK": "Ask",
    "LEAVING_CONVERSATION": "Exit", "Spec": "Spec", "WAITING_CLARIFICATION": "Clar",
    "WAITING_APPROVAL": "Appr", "IMPLEMENTING": "Impl", "VERIFYING": "Verif",
    "PUBLISHING": "Publ", "IMPLEMENTED": "Ready", "MERGED": "Merge", "RELEASED": "Rel",
    "CLEANING_UP": "Clean", "DONE": "DONE", "DECLINED": "Decl", "FAILED": "Fail",
    **{f"release:{stage}": label for stage, (label, _) in release_progress.HEADLINES.items()
       if stage not in {"pending", "complete", "cleanup"}},
}
MANAGED_PREFIX = "|".join(map(re.escape, TITLE_STATES.values()))
WAITING = {"NEW", "WAITING_CLARIFICATION", "WAITING_APPROVAL", "PRE_DRAFT_ASK"}
SUCCESS = {"IMPLEMENTED", "MERGED", "RELEASED", "DONE"}
FAILURE = {"FAILED", "DECLINED"}
ICON_CHOICES = (
    ("⏳", "💬", "❓", "🟡"), ("⚙", "🔧", "💻", "🔵"),
    ("✅", "👍", "⭐", "🟢"), ("❌", "⚠", "🚫", "🔴"),
)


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
    if "icon_state" not in columns:
        for column, declaration in (
            ("icon_state", "TEXT"), ("icon_next_at", "INTEGER NOT NULL DEFAULT 0"),
            ("generation", "INTEGER NOT NULL DEFAULT 0"), ("title_dirty", "INTEGER NOT NULL DEFAULT 0"),
            ("short_label", "INTEGER NOT NULL DEFAULT 0"),
        ):
            await conn.exec_driver_sql(f"ALTER TABLE topic_titles ADD COLUMN {column} {declaration}")
        state = display_sql("t.state", "t.start_mode")
        await conn.exec_driver_sql(f"""
            INSERT INTO topic_titles(chat_id,thread_id,applied_state,icon_state)
            SELECT t.chat_id,t.thread_id,{state},{state} FROM tasks t WHERE t.thread_id>1
            ON CONFLICT(chat_id,thread_id) DO UPDATE SET icon_state=excluded.icon_state
        """)
    await conn.exec_driver_sql(f"""
        CREATE TRIGGER IF NOT EXISTS task_topic_presentation AFTER UPDATE OF state,start_mode ON tasks
        WHEN NEW.thread_id>1 AND ({display_sql('NEW.state', 'NEW.start_mode')})
                                 IS NOT ({display_sql('OLD.state', 'OLD.start_mode')})
        BEGIN
            INSERT INTO topic_titles(chat_id,thread_id,title_dirty,short_label) VALUES(NEW.chat_id,NEW.thread_id,1,1)
            ON CONFLICT(chat_id,thread_id) DO UPDATE SET generation=generation+1, title_dirty=1, short_label=1,
                next_attempt_at=0, icon_state=NULL, icon_next_at=0;
        END
    """)


async def observe(engine: AsyncEngine, chat_id: int, thread_id: int, message_id: int, name: str) -> None:
    async with engine.begin() as conn:
        task_id = (await conn.exec_driver_sql(
            "SELECT id FROM tasks WHERE chat_id = ? AND thread_id = ?", (chat_id, thread_id),
        )).scalar_one_or_none()
        if task_id is not None:
            name = re.sub(rf"^\[(?:[A-Z_]+|{MANAGED_PREFIX}|Explore preparation|Ask preparation)\] #{task_id} · ",
                          "", name, count=1)
        await conn.exec_driver_sql("""
            INSERT INTO topic_titles(chat_id, thread_id, base_title, message_id) VALUES (?, ?, ?, ?)
            ON CONFLICT(chat_id, thread_id) DO UPDATE SET
                base_title = excluded.base_title, message_id = excluded.message_id,
                title_dirty = 1, next_attempt_at = 0
            WHERE excluded.message_id > topic_titles.message_id
        """, (chat_id, thread_id, name, message_id))


def render(state: str, task_id: int, name: str | None, *, legacy: bool = False) -> str:
    label = state if legacy else TITLE_STATES.get(state, state[:5])
    prefix = f"[{label}] #{task_id} · "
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
                   p.base_title, p.applied_state, p.short_label, coalesce(p.generation,0) AS generation,
                   p.title_dirty, coalesce(p.message_id, 0) AS message_id
            FROM task_topics t JOIN tasks task ON task.id=t.id
            LEFT JOIN topic_titles p ON p.chat_id=t.chat_id AND p.thread_id=t.thread_id
            WHERE t.chat_id=? AND t.thread_id>1 AND NOT t.missing
              AND ((? IS NULL AND (p.applied_state IS NOT display_state OR p.title_dirty
                                   OR t.state IN ('IMPLEMENTED','RELEASED','CLEANING_UP'))
                    AND coalesce(p.next_attempt_at, 0)<=?)
                   OR (t.id=? AND NOT t.complete))
            ORDER BY coalesce(p.next_attempt_at, 0), t.id
        """, (chat_id, task_id, int(time()), task_id))).all()
        for row in rows:
            state = row.display_state
            if row.state in {"IMPLEMENTED", "RELEASED", "CLEANING_UP"}:
                progress = await release_progress.load(conn, row.id)
                if progress and progress.headline == "cleanup":
                    state = "CLEANING_UP"
                elif progress and progress.headline not in {"complete", "pending"}:
                    state = f"release:{progress.headline}"
            if task_id is not None or row.title_dirty or row.applied_state != state:
                break
        else:
            return False
        await conn.exec_driver_sql("""
            INSERT OR IGNORE INTO topic_titles(chat_id, thread_id) VALUES (?, ?)
        """, (chat_id, row.thread_id))

    legacy = not row.short_label and row.applied_state == state
    delay = await edit_title(chat_id, row.thread_id, render(state, row.id, row.base_title, legacy=legacy))
    async with engine.begin() as conn:
        if delay is None:
            await task_topics.mark_missing(conn, chat_id, row.thread_id)
        else:
            await conn.exec_driver_sql("""
                UPDATE topic_titles SET applied_state=coalesce(?,applied_state), failed=?, next_attempt_at=?, checked_at=?,
                    title_dirty=?,short_label=?
                WHERE chat_id=? AND thread_id=? AND message_id=? AND generation=?
                  AND NOT EXISTS (SELECT 1 FROM missing_topics WHERE chat_id=? AND thread_id=?)
            """, (None if delay else state, bool(delay), int(time()) + delay if delay else 0, int(time()),
                  bool(delay), not legacy, chat_id, row.thread_id, row.message_id, row.generation, chat_id, row.thread_id))
    return True


async def sync_icon(engine, chat_id, edit_icon):
    async with engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        row = (await conn.exec_driver_sql(f"""
            SELECT t.thread_id, {display_sql('t.state', 'task.start_mode')} AS display_state,
                   coalesce(p.generation,0) AS generation
            FROM task_topics t JOIN tasks task ON task.id=t.id
            LEFT JOIN topic_titles p ON p.chat_id=t.chat_id AND p.thread_id=t.thread_id
            WHERE t.chat_id=? AND t.thread_id>1 AND NOT t.missing
              AND p.icon_state IS NOT display_state AND coalesce(p.icon_next_at,0)<=?
            ORDER BY coalesce(p.icon_next_at,0),t.id LIMIT 1
        """, (chat_id, int(time())))).first()
        if not row:
            return False
        await conn.exec_driver_sql("INSERT OR IGNORE INTO topic_titles(chat_id,thread_id) VALUES(?,?)",
                                   (chat_id, row.thread_id))
    group = 0 if row.display_state in WAITING else 2 if row.display_state in SUCCESS else 3 if row.display_state in FAILURE else 1
    delay = await edit_icon(chat_id, row.thread_id, group)
    async with engine.begin() as conn:
        await conn.exec_driver_sql("""
            UPDATE topic_titles SET icon_state=?,icon_next_at=? WHERE chat_id=? AND thread_id=? AND generation=?
        """, (None if delay else row.display_state, int(time()) + delay if delay else 0,
              chat_id, row.thread_id, row.generation))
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
