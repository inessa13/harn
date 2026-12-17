"""Reserve drafting work and retain its session and result across restarts."""

import json
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from .config import Settings
from .revisions import Snapshot, binding


class DraftError(Exception):
    """A terminal drafting failure safe to show in the task topic."""


def parse_result(message: str | None) -> dict:
    try:
        result = json.loads(message)
        # SQLite TEXT and outbound Telegram strings must encode as Unicode.
        json.dumps(result, ensure_ascii=False).encode("utf-8")
        if isinstance(result, dict):
            if result.keys() == {"summary"} and isinstance(result["summary"], str) and result["summary"].strip():
                return result
            if result.keys() == {"questions"}:
                questions = result["questions"]
                if (isinstance(questions, list) and questions
                        and all(isinstance(q, str) and q.strip() for q in questions)
                        and len("\n".join(questions).encode("utf-16-le")) <= 8192):
                    return result
    except (TypeError, ValueError, RecursionError):
        pass
    raise DraftError("Codex must return clarification questions or a draft summary.")


async def migrate(conn: AsyncConnection, legacy_model: str) -> None:
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS draft_sessions (
            task_id INTEGER PRIMARY KEY REFERENCES tasks(id), thread_id TEXT
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS draft_runs (
            run_id TEXT PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES draft_sessions(task_id),
            input TEXT NOT NULL, resume_thread TEXT, state TEXT NOT NULL,
            deadline INTEGER, thread_id TEXT, result TEXT, error TEXT, failed_from TEXT,
            cleaned INTEGER NOT NULL DEFAULT 0, model TEXT
        )
    """)
    columns = {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(draft_runs)")}
    if "failed_from" not in columns:
        await conn.exec_driver_sql("ALTER TABLE draft_runs ADD COLUMN failed_from TEXT")
        # These diagnostics in the previous release were emitted only before launch.
        await conn.exec_driver_sql("""
            UPDATE draft_runs SET failed_from = 'reserved' WHERE state = 'failed' AND error IN (
                'The configured drafting image or network is missing.',
                'The drafting worker timed out before launch.',
                'The prepared workspace could not be mounted.',
                'Check the task workspace bind paths.'
            )
        """)
    if "model" not in columns:
        await conn.exec_driver_sql("ALTER TABLE draft_runs ADD COLUMN model TEXT")
    await conn.exec_driver_sql("""
        UPDATE draft_runs SET model = ? WHERE model IS NULL AND state IN ('reserved', 'launched')
    """, (legacy_model,))
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS forum_models (chat_id INTEGER PRIMARY KEY, model TEXT NOT NULL)
    """)
    await conn.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS draft_history ON draft_runs(task_id)
    """)
    await conn.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS pending_draft_runs ON draft_runs((state = 'queued'))
        WHERE cleaned = 0
    """)
    await conn.exec_driver_sql("""
        CREATE UNIQUE INDEX IF NOT EXISTS draft_slot ON draft_runs ((1))
        WHERE state IN ('reserved', 'launched')
    """)


    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS draft_events (
            id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES draft_runs(run_id),
            kind TEXT NOT NULL, reply TEXT NOT NULL, message_id INTEGER,
            next_attempt_at INTEGER DEFAULT 0, UNIQUE(run_id, kind)
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS draft_revisions (
            task_id INTEGER NOT NULL REFERENCES tasks(id), revision INTEGER NOT NULL,
            run_id TEXT NOT NULL UNIQUE REFERENCES draft_runs(run_id), summary TEXT NOT NULL,
            archive BLOB NOT NULL, sha256 TEXT NOT NULL, approval_key TEXT NOT NULL UNIQUE,
            PRIMARY KEY(task_id, revision)
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS draft_approvals (
            task_id INTEGER NOT NULL, revision INTEGER NOT NULL, sha256 TEXT NOT NULL,
            user_id INTEGER NOT NULL, approved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(task_id, revision),
            FOREIGN KEY(task_id, revision) REFERENCES draft_revisions(task_id, revision)
        )
    """)
    await conn.exec_driver_sql("""
        INSERT INTO draft_events(run_id, kind, reply)
        SELECT v.run_id, 'card', '' FROM draft_revisions v
        JOIN draft_events e ON e.run_id = v.run_id AND e.kind = 'snapshot'
        JOIN tasks t ON t.id = v.task_id
        WHERE t.state = 'WAITING_APPROVAL'
          AND v.run_id = (SELECT run_id FROM draft_runs WHERE task_id = t.id ORDER BY rowid DESC LIMIT 1)
        ON CONFLICT(run_id, kind) DO NOTHING
    """)
    await conn.exec_driver_sql("""
        INSERT INTO draft_events(run_id, kind, reply)
        SELECT run_id, 'retire', '' FROM draft_events
        WHERE kind = 'snapshot' AND message_id IS NOT NULL
        ON CONFLICT(run_id, kind) DO NOTHING
    """)
    await conn.exec_driver_sql("""
        UPDATE draft_events SET next_attempt_at = NULL
        WHERE kind = 'snapshot' AND next_attempt_at IS NOT NULL
    """)
    # Old workers saved the result before removing the container. Adopt only the
    # latest result for tasks still at the handoff, including already-cleaned runs.
    rows = (await conn.exec_driver_sql("""
        SELECT r.run_id, r.task_id, r.result FROM draft_runs r JOIN tasks t ON t.id = r.task_id
        WHERE t.state = 'SPEC_DRAFTING' AND r.state = 'completed'
          AND r.rowid = (SELECT MAX(rowid) FROM draft_runs WHERE task_id = t.id)
    """)).all()
    for row in rows:
        try:
            result = parse_result(row.result)
        except DraftError as exc:
            await conn.exec_driver_sql(
                "UPDATE draft_runs SET failed_from = state, state = 'failed', error = ? WHERE run_id = ?",
                (str(exc), row.run_id),
            )
            await record_failure(conn, row.run_id, row.task_id, str(exc))
            continue
        if "questions" in result:
            await ask_questions(conn, row.run_id, row.task_id, result["questions"])


async def record_failure(conn: AsyncConnection, run_id: str, task_id: int, error: str) -> None:
    await conn.exec_driver_sql(
        "INSERT INTO draft_events(run_id, kind, reply) VALUES (?, 'failure', ?)",
        (run_id, f"Task #{task_id} failed during SPEC_DRAFTING: {error} Use /retry to try again."),
    )
    failure = json.dumps({"stage": "SPEC_DRAFTING", "reason": error})
    await conn.exec_driver_sql("UPDATE tasks SET state = 'FAILED', latest_failure = ? WHERE id = ?", (failure, task_id))


async def ask_questions(conn: AsyncConnection, run_id: str, task_id: int, questions: list[str]) -> None:
    await conn.exec_driver_sql("UPDATE tasks SET state = 'WAITING_CLARIFICATION' WHERE id = ?", (task_id,))
    await conn.exec_driver_sql(
        "INSERT INTO draft_events(run_id, kind, reply) VALUES (?, 'question', ?)",
        (run_id, "\n".join(questions)),
    )


async def enqueue_initial(conn: AsyncConnection, task_id: int) -> bool:
    inserted = await conn.exec_driver_sql(
        "INSERT INTO draft_sessions(task_id) VALUES (?) ON CONFLICT DO NOTHING", (task_id,)
    )
    if inserted.rowcount:
        await conn.exec_driver_sql("""
            INSERT INTO draft_runs(run_id, task_id, input, state)
            SELECT ?, id, description, 'queued' FROM tasks WHERE id = ?
        """, (uuid4().hex, task_id))
    return bool(inserted.rowcount)


async def enqueue_continuation(conn: AsyncConnection, task_id: int, answer: str) -> bool:
    """Call within the transaction that accepts a reply to the current question."""
    inserted = await conn.exec_driver_sql("""
        INSERT INTO draft_runs(run_id, task_id, input, resume_thread, state)
        SELECT ?, s.task_id, ?, s.thread_id, 'queued' FROM draft_sessions s
        WHERE s.task_id = ? AND s.thread_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM draft_runs WHERE task_id = s.task_id
            AND state IN ('queued','reserved','launched')
        )
    """, (uuid4().hex, answer, task_id))
    return bool(inserted.rowcount)


async def retry_failure(conn: AsyncConnection, task_id: int) -> bool:
    inserted = await conn.exec_driver_sql("""
        INSERT INTO draft_runs(run_id, task_id, input, resume_thread, state)
        SELECT ?, task_id, input, COALESCE(thread_id, resume_thread), 'queued' FROM draft_runs
        WHERE rowid = (SELECT MAX(rowid) FROM draft_runs WHERE task_id = ?)
          AND state = 'failed'
    """, (uuid4().hex, task_id))
    if inserted.rowcount:
        await conn.exec_driver_sql(
            "UPDATE tasks SET state = 'SPEC_DRAFTING', latest_failure = NULL WHERE id = ?", (task_id,)
        )
    return bool(inserted.rowcount)


async def effective_model(conn: AsyncConnection, chat_id: int, settings: Settings) -> str:
    selected = (await conn.exec_driver_sql(
        "SELECT model FROM forum_models WHERE chat_id = ?", (chat_id,),
    )).scalar_one_or_none()
    return selected if selected in settings.available_models else settings.draft_model


@dataclass(frozen=True)
class Run:
    run_id: str
    task_id: int
    input: str
    resume_thread: str | None
    state: str
    deadline: int
    projects: list[str]
    thread_id: str | None
    model: str | None


class DraftQueue:
    def __init__(self, engine: AsyncEngine, settings: Settings):
        self.engine = engine
        self.settings = settings

    async def next_run(self, now: int, timeout: int) -> Run | None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            # Finish cleanup after a crash before claiming the next workspace.
            row = (await conn.exec_driver_sql("""
                SELECT r.run_id, r.task_id, r.input, r.resume_thread, r.state, r.deadline, t.projects, r.thread_id, r.model, t.chat_id
                FROM draft_runs r JOIN tasks t ON r.task_id = t.id
                WHERE r.cleaned = 0 ORDER BY r.state = 'queued', r.rowid LIMIT 1
            """)).one_or_none()
            if row is None:
                return None
            state, deadline, model = row.state, row.deadline, row.model
            if state == "queued":
                state, deadline = "reserved", now + timeout
                model = await effective_model(conn, row.chat_id, self.settings)
                await conn.exec_driver_sql(
                    "UPDATE draft_runs SET state = ?, deadline = ?, model = ? WHERE run_id = ?",
                    (state, deadline, model, row.run_id),
                )
            return Run(row.run_id, row.task_id, row.input, row.resume_thread, state,
                       deadline, list(json.loads(row.projects)), row.thread_id, model)

    async def launched(self, run: Run) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql(
                "UPDATE draft_runs SET state = 'launched' WHERE run_id = ? AND state = 'reserved'",
                (run.run_id,),
            )

    async def thread(self, run: Run, thread_id: str) -> None:
        async with self.engine.begin() as conn:
            updated = await conn.exec_driver_sql("""
                UPDATE draft_runs SET thread_id = ? WHERE run_id = ? AND thread_id IS NULL
                AND state = 'launched'
            """, (thread_id, run.run_id))
            if updated.rowcount:
                await conn.exec_driver_sql(
                    "UPDATE draft_sessions SET thread_id = ? WHERE task_id = ?", (thread_id, run.task_id)
                )

    async def pending_review(self):
        """Older releases cleaned completed runs before they could publish a revision."""
        async with self.engine.connect() as conn:
            return (await conn.exec_driver_sql("""
                SELECT r.run_id, r.task_id, r.result FROM tasks t JOIN draft_runs r ON t.id = r.task_id
                WHERE t.state = 'SPEC_DRAFTING' AND r.state = 'completed'
                  AND r.rowid = (SELECT MAX(rowid) FROM draft_runs WHERE task_id = t.id)
                ORDER BY r.rowid LIMIT 1
            """)).first()

    async def finish(self, run: Run, *, result: dict | None = None, error: str | None = None,
                     snapshot: Snapshot | None = None) -> None:
        await self.save_result(run.run_id, run.task_id, result, error, snapshot)

    async def save_result(self, run_id: str, task_id: int, result: dict | None, error: str | None,
                          snapshot: Snapshot | None, *, legacy: bool = False) -> None:
        async with self.engine.begin() as conn:
            changed = await conn.exec_driver_sql("""
                UPDATE draft_runs SET failed_from = CASE WHEN ? IS NOT NULL THEN state END,
                                      state = ?, result = COALESCE(?, result), error = ?
                WHERE run_id = ? AND task_id = ?
                  AND ((? = 0 AND state IN ('reserved', 'launched')) OR (? AND state = 'completed'))
                  AND rowid = (SELECT MAX(rowid) FROM draft_runs WHERE task_id = ?)
                  AND EXISTS (SELECT 1 FROM tasks WHERE id = ? AND state = 'SPEC_DRAFTING')
            """, (error, "failed" if error else "completed", json.dumps(result) if result else None,
                  error, run_id, task_id, legacy, legacy, task_id, task_id))
            if not changed.rowcount:
                return
            if result and "questions" in result:
                await ask_questions(conn, run_id, task_id, result["questions"])
            elif snapshot is not None:
                revision = (await conn.exec_driver_sql(
                    "SELECT COALESCE(MAX(revision), 0) + 1 FROM draft_revisions WHERE task_id = ?", (task_id,)
                )).scalar_one()
                digest = snapshot.digest
                summary = result["summary"]
                await conn.exec_driver_sql("""
                    INSERT INTO draft_revisions(task_id, revision, run_id, summary, archive, sha256, approval_key)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (task_id, revision, run_id, summary, snapshot.data, digest, binding(run_id, revision, digest)))
                await conn.exec_driver_sql("UPDATE tasks SET state = 'WAITING_APPROVAL' WHERE id = ?", (task_id,))
                await conn.exec_driver_sql(
                    "INSERT INTO draft_events(run_id, kind, reply) VALUES (?, ?, ?)",
                    [(run_id, "summary", f"Task #{task_id} · revision v{revision}\n{summary}"),
                     (run_id, "card", "")],
                )
            if error:
                await record_failure(conn, run_id, task_id, error)

    async def cleaned(self, run: Run) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql(
                "UPDATE draft_runs SET cleaned = 1 WHERE run_id = ? AND state IN ('completed','failed')",
                (run.run_id,),
            )
