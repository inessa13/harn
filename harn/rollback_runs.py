"""Durable confirmation, single-attempt dispatch and read-only recovery."""

import asyncio
import logging
from secrets import token_hex

from sqlalchemy.exc import OperationalError

from . import release_runs
from .deployments import Deployments, Run
from .git_urls import Repository
from .release_versioning import PROXY
from .interfaces import Failure, ProviderError
from .revision_labels import label, short
from .status import checkpoint, retrying

log = logging.getLogger(__name__)
UNKNOWN = "Dispatch outcome unknown. Check CI before requesting another rollback. No automatic retry."


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS rollbacks (
            token TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL, alias TEXT NOT NULL, url TEXT NOT NULL,
            current_id TEXT NOT NULL, current_sha TEXT NOT NULL, latest_id TEXT NOT NULL,
            latest_state TEXT NOT NULL, target TEXT NOT NULL, state TEXT NOT NULL, run_id TEXT, run_url TEXT,
            warning TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    if "environment" not in {r.name for r in await conn.exec_driver_sql("PRAGMA table_info(rollbacks)")}:
        await conn.exec_driver_sql("ALTER TABLE rollbacks ADD COLUMN environment TEXT NOT NULL DEFAULT 'staging'")
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS rollback_events (
            id INTEGER PRIMARY KEY, token TEXT NOT NULL REFERENCES rollbacks(token),
            reply TEXT NOT NULL, markup TEXT, next_attempt_at INTEGER DEFAULT 0
        )
    """)


async def propose(store, message, alias, repo, active, latest, target, *, source=None, environment="staging"):
    token = token_hex(16)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        if source and not (await conn.exec_driver_sql("""
            SELECT 1 FROM release_messages WHERE chat_id=? AND thread_id=? AND message_id=? AND revision=?
              AND close_update IS NULL AND NOT history_unavailable
        """, (message.chat_id, message.thread_id, source.message_id, source.revision))).first():
            return None
        if await release_runs.generation(conn, release_runs.service(repo.url)) is None:
            return None
        await conn.exec_driver_sql("""
            INSERT INTO rollbacks(token,chat_id,thread_id,user_id,alias,url,current_id,current_sha,
                                  latest_id,latest_state,target,service,environment,state) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'pending')
        """, (token, message.chat_id, message.thread_id, message.user_id, alias, repo.url,
              active.id, active.sha, latest.id, latest.state, target, release_runs.service(repo.url), environment))
    return token


async def pending(store, message, token):
    async with store.engine.connect() as conn:
        return (await conn.exec_driver_sql("""
            SELECT * FROM rollbacks WHERE token=? AND chat_id=? AND thread_id=? AND user_id=? AND state='pending'
        """, (token, message.chat_id, message.thread_id, message.user_id))).first()


async def claim(store, token, state):
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        row = (await conn.exec_driver_sql(
            "SELECT service FROM rollbacks WHERE token=? AND state='pending'", (token,)
        )).first()
        if not row or (state == "dispatching" and not await release_runs.reserve(conn, row.service, token)):
            return False
        await conn.exec_driver_sql("UPDATE rollbacks SET state=? WHERE token=?", (state, token))
        return True


async def notice(conn, row, text, markup=None, revision=None):
    await conn.exec_driver_sql("""
        INSERT INTO rollback_events(token,reply,markup) VALUES (?,?,?)
    """, (row.token, f"{text}\n\nProject: {row.alias}\nEnvironment: {row.environment}\nTarget: {revision or short(row.target)}", markup))


async def dispatched(store, row, state, text, run: Run | None = None, markup=None, *, revision=None):
    async with store.engine.begin() as conn:
        result = await conn.exec_driver_sql("""
            UPDATE rollbacks SET state=?,run_id=?,run_url=? WHERE token=? AND state='dispatching'
        """, (state, run.id if run else None, run.url if run else None, row.token))
        if result.rowcount:
            if state == "rejected":
                await release_runs.free(conn, row.token)
            await notice(conn, row, text, markup, revision)


async def recover_rollbacks(store, settings=None):
    # Called once before polling. The provider may have accepted an interrupted POST.
    async with store.engine.connect() as conn:
        unresolved = (await conn.exec_driver_sql(
            "SELECT token,url,target FROM rollbacks WHERE state='dispatching'"
        )).all()
    labels = await asyncio.gather(*(label(settings, row.url, row.target) for row in unresolved))
    revisions = dict(zip((row.token for row in unresolved), labels))
    async with store.engine.begin() as conn:
        rows = await conn.exec_driver_sql("""
            UPDATE rollbacks SET state='unknown' WHERE state='dispatching' RETURNING *
        """)
        for row in rows:
            await notice(conn, row, UNKNOWN, revision=revisions.get(row.token))


async def check_rollbacks(settings, store):
    async with store.engine.connect() as conn:
        rows = (await conn.exec_driver_sql(
            """SELECT * FROM rollbacks WHERE (state='running' OR
                (state='unknown' AND run_id IS NULL AND alias='reverse-proxy')) AND chat_id=?""", (settings.chat_id,)
        )).all()
    for row in rows:
        api = Deployments(Repository.parse(row.url), settings)
        try:
            if row.state == "unknown":
                if Repository.parse(row.url) == PROXY:
                    found = await api.recover_proxy(row.target, {"latest": row.latest_id, "current": row.current_id})
                    if found:
                        async with store.engine.begin() as conn:
                            await conn.exec_driver_sql("""
                                UPDATE rollbacks SET state='running', run_id=?, run_url=?
                                WHERE token=? AND state='unknown' AND run_id IS NULL
                            """, (found.id, found.url, row.token))
                continue
            if row.environment == "staging" and Repository.parse(row.url) != PROXY:
                state = await api.result(row.run_id)
            else:
                api = api.for_environment(row.environment)
                outcome, deployment = await api.evidence(Run(row.run_id, row.run_url), row.target)
                if outcome == "UNKNOWN" or (deployment and deployment in (row.current_id, row.latest_id)):
                    async with store.engine.begin() as conn:
                        await conn.exec_driver_sql("UPDATE rollbacks SET state='unknown' WHERE token=?", (row.token,))
                        await notice(conn, row, UNKNOWN)
                    continue
                state = {"RELEASED": "success", "FAILED": "failure"}.get(outcome)
        except ProviderError as exc:
            if exc.kind in (Failure.CREDENTIALS, Failure.DENIED) and row.warning != str(exc):
                revision = await label(settings, row.url, row.target)
                async with store.engine.begin() as conn:
                    await conn.exec_driver_sql("UPDATE rollbacks SET warning=? WHERE token=?", (str(exc), row.token))
                    await notice(conn, row, f"Cannot check rollback yet. {exc}", revision=revision)
            continue
        if state:
            revision = await label(settings, row.url, row.target)
            async with store.engine.begin() as conn:
                result = await conn.exec_driver_sql(
                    "UPDATE rollbacks SET state=? WHERE token=? AND state='running'", (state, row.token)
                )
                if result.rowcount:
                    await release_runs.free(conn, row.token)
                    outcome = "✅ Rollback succeeded" if state == "success" else "❌ Rollback failed"
                    await notice(conn, row, f"{outcome}\n{row.run_url}", revision=revision)


async def run_rollbacks(settings, store):
    while True:
        try:
            await check_rollbacks(settings, store)
        except OperationalError:
            retrying(15)
            log.warning("SQLite temporarily unavailable for rollback tracking")
        else:
            checkpoint()
        await asyncio.sleep(15)
