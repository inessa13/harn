from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, replace
from pathlib import Path
from time import time
from uuid import uuid4

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from . import (
    artifact_runs, automation, draft_runs, finalization_runs, publication_runs, rebase_runs, release_controls,
    release_progress, release_runs, rollback_runs, session_usage, spec_recordings, spec_repair_runs, start_modes,
    opening_intake, task_topics, topic_prompts, topic_titles, verification_runs,
)
from .config import DEFAULT_DRAFT_MODEL, Settings
from .display_state import display
from .intake import IncomingMessage, has_repos_header
from .revisions import RevisionError, binding, snapshot_files
from .status import LoopHealth


log = logging.getLogger(__name__)
DRAFTING_NOTICE = "The workspace is ready. Specification drafting is queued."


@dataclass(frozen=True)
class PendingReply:
    id: int
    chat_id: int
    thread_id: int
    text: str
    source: str
    markup: str | None = None
    reply_to: int | None = None
    generation: int | None = None
    literal: bool = False
    refresh_at: int | None = None


@dataclass(frozen=True)
class ExecutionFailure:
    stage: str
    reason: str
    project: str | None = None


@dataclass(frozen=True)
class Task:
    id: int
    state: str
    description: str
    projects: dict[str, str]
    created_at: str | None
    failure: ExecutionFailure | None
    drafting: str | None = None
    prompt_sent: bool = False
    revision: int | None = None
    card_sent: bool = False
    approved_revision: int | None = None
    recording_scheduled: bool = False
    recording_candidate: str | None = None
    spec_commit: str | None = None
    spec_url: str | None = None
    implementation: str | None = None
    implementation_notice: str | None = None
    verification: str | None = None
    publication: str | None = None
    artifact_state: str | None = None
    artifact_details: str | None = None
    artifact_links: list[tuple[str, str]] | None = None
    start_mode: str | None = None
    conversation_pending: bool = False
    progress: str | None = None
    draft_action: bool = False
    auto_enabled: bool = False


@dataclass(frozen=True)
class Preparation:
    task_id: int
    attempt: int
    projects: dict[str, str]
    mode: str = start_modes.DRAFT


@dataclass(frozen=True)
class ProjectBase:
    url: str
    branch: str
    sha: str
    verification_image: str
    verification_command: str


MESSAGE_LIFETIME = 48 * 60 * 60


@dataclass(frozen=True)
class Cleanup:
    update_id: int
    chat_id: int
    thread_id: int
    cutoff: int
    cursor: int
    single_until: int
    partial: bool


class Store:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine
        self.release_edit_lock = asyncio.Lock()
        self.history_watches = {}
        self.forum_icons = {}
        self.history_watch_tasks = set()
        self.history_load_tasks = set()
        self.history_watch_workers = {}
        self.health = LoopHealth()

    @classmethod
    async def open(cls, path: Path, *, legacy_model: str = DEFAULT_DRAFT_MODEL) -> Store:
        path.parent.mkdir(parents=True, exist_ok=True)
        engine = create_async_engine(URL.create("sqlite+aiosqlite", database=str(path)))
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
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
                columns = {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(tasks)")}
                if "created_at" not in columns:
                    await conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN created_at TEXT")
                if "latest_failure" not in columns:
                    await conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN latest_failure TEXT")
                if "preparation_attempt" not in columns:
                    await conn.exec_driver_sql(
                        "ALTER TABLE tasks ADD COLUMN preparation_attempt INTEGER NOT NULL DEFAULT 0"
                    )
                for name, definition in (("start_mode", "TEXT"), ("start_token", "TEXT"),
                                         ("sources_ready", "INTEGER NOT NULL DEFAULT 0")):
                    if name not in columns:
                        await conn.exec_driver_sql(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")
                await conn.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS project_bases (
                        task_id INTEGER NOT NULL REFERENCES tasks(id), alias TEXT NOT NULL,
                        url TEXT NOT NULL, branch TEXT NOT NULL, sha TEXT NOT NULL,
                        verification_image TEXT NOT NULL, verification_command TEXT NOT NULL,
                        PRIMARY KEY (task_id, alias)
                    )
                """)
                await conn.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS preparation_events (
                        id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id),
                        attempt INTEGER NOT NULL, reply TEXT NOT NULL, next_attempt_at INTEGER DEFAULT 0,
                        UNIQUE (task_id, attempt)
                    )
                """)
                await draft_runs.migrate(conn, legacy_model)
                await topic_titles.migrate(conn)
                await opening_intake.migrate(conn)
                await spec_recordings.migrate(conn)
                await verification_runs.migrate(conn)
                await publication_runs.migrate(conn)
                await rollback_runs.migrate(conn)
                await release_runs.migrate(conn)
                await automation.migrate(conn)
                await release_controls.migrate(conn)
                await conn.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS revision_readers (
                        task_id INTEGER NOT NULL REFERENCES tasks(id), message_id INTEGER NOT NULL,
                        PRIMARY KEY(task_id, message_id)
                    )
                """)
                reader_columns = {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(revision_readers)")}
                if "closing" not in reader_columns:
                    await conn.exec_driver_sql("ALTER TABLE revision_readers ADD COLUMN closing INTEGER NOT NULL DEFAULT 0")
                    await conn.exec_driver_sql("ALTER TABLE revision_readers ADD COLUMN next_attempt_at INTEGER")
                await conn.exec_driver_sql("""
                    UPDATE preparation_events AS e SET reply = 'Task #' || task_id || ' · Spec' ||
                        char(10) || CASE WHEN EXISTS (SELECT 1 FROM draft_runs WHERE task_id = e.task_id)
                            THEN ? ELSE 'The workspace is ready. Use /retry in this topic to start drafting.' END
                    WHERE next_attempt_at IS NOT NULL AND reply LIKE
                        '%This version does not start specification drafting automatically.'
                """, (DRAFTING_NOTICE,))
                await conn.exec_driver_sql("""
                    UPDATE preparation_events SET reply=replace(reply,' · SPEC_DRAFTING'||char(10),' · Spec'||char(10))
                    WHERE next_attempt_at IS NOT NULL AND reply LIKE 'Task #% · SPEC_DRAFTING%'
                """)
                # This row also queues the reply for the processed update.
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
                columns = {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(processed_updates)")}
                if "markup" not in columns:
                    await conn.exec_driver_sql("ALTER TABLE processed_updates ADD COLUMN markup TEXT")
                if "literal" not in columns:
                    await conn.exec_driver_sql("ALTER TABLE processed_updates ADD COLUMN literal INTEGER NOT NULL DEFAULT 0")
                await conn.exec_driver_sql("""
                    UPDATE processed_updates SET reply=replace(reply,' · RECORDING_SPEC'||char(10),' · Spec'||char(10))
                    WHERE next_attempt_at IS NOT NULL AND task_id IS NOT NULL AND reply LIKE 'Task #% · RECORDING_SPEC%'
                """)
                await start_modes.refresh_pending_choosers(conn)
                await conn.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS usage_pages (
                        id INTEGER PRIMARY KEY, update_id INTEGER NOT NULL REFERENCES processed_updates(update_id),
                        reply TEXT NOT NULL, next_attempt_at INTEGER DEFAULT 0
                    )
                """)
                await artifact_runs.migrate(conn)
                await task_topics.migrate(conn)
                await session_usage.migrate(conn)
                await release_runs.migrate_task_states(conn)
                await finalization_runs.recover_announcements(conn)
                await release_progress.migrate(conn)
                await conn.exec_driver_sql("""
                    CREATE INDEX IF NOT EXISTS pending_replies ON processed_updates(next_attempt_at)
                    WHERE next_attempt_at IS NOT NULL
                """)
                await conn.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS topic_messages (
                        chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
                        message_id INTEGER NOT NULL, sent_at INTEGER NOT NULL,
                        PRIMARY KEY(chat_id, thread_id, message_id)
                    )
                """)
                await conn.exec_driver_sql("""
                    CREATE INDEX IF NOT EXISTS topic_message_age ON topic_messages(sent_at)
                """)
                await conn.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS topic_modes (
                        chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
                        notes INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(chat_id, thread_id)
                    )
                """)
                mode_columns = {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(topic_modes)")}
                if "ask" not in mode_columns:
                    await conn.exec_driver_sql("ALTER TABLE topic_modes ADD COLUMN ask INTEGER NOT NULL DEFAULT 0")
                await conn.exec_driver_sql("""
                    CREATE TRIGGER IF NOT EXISTS reset_ask_after_review AFTER UPDATE OF state ON tasks
                    WHEN OLD.state = 'WAITING_APPROVAL' AND NEW.state != 'WAITING_APPROVAL'
                    BEGIN
                        UPDATE topic_modes SET ask = 0 WHERE chat_id = OLD.chat_id AND thread_id = OLD.thread_id;
                    END
                """)
                await conn.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS cleanup_prompts (
                        update_id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL, cutoff INTEGER NOT NULL, expires INTEGER NOT NULL,
                        state TEXT NOT NULL DEFAULT 'active', message_id INTEGER, edit_pending INTEGER NOT NULL DEFAULT 0
                    )
                """)
                await conn.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS retired_draft_messages (
                        chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, PRIMARY KEY(chat_id,message_id)
                    )
                """)
                await conn.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS cleanups (
                        update_id INTEGER PRIMARY KEY REFERENCES processed_updates(update_id),
                        cutoff INTEGER NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
                        single_until INTEGER NOT NULL DEFAULT 0, partial INTEGER NOT NULL DEFAULT 0,
                        retry_at INTEGER NOT NULL DEFAULT 0
                    )
                """)
                cleanup_columns = {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(cleanup_prompts)")}
                if "result" not in cleanup_columns:
                    await conn.exec_driver_sql("ALTER TABLE cleanup_prompts ADD COLUMN result TEXT")
                    await conn.exec_driver_sql("ALTER TABLE cleanup_prompts ADD COLUMN edit_at INTEGER NOT NULL DEFAULT 0")
                    await conn.exec_driver_sql("""
                        UPDATE cleanup_prompts SET result=(SELECT reply FROM processed_updates p WHERE p.update_id=cleanup_prompts.update_id),
                                                   edit_pending=1
                        WHERE state='confirmed' AND EXISTS (SELECT 1 FROM processed_updates p
                            WHERE p.update_id=cleanup_prompts.update_id AND p.markup IS NULL AND p.next_attempt_at IS NOT NULL)
                    """)
                    await conn.exec_driver_sql("""
                        UPDATE processed_updates SET next_attempt_at=NULL WHERE update_id IN (
                            SELECT update_id FROM cleanup_prompts WHERE result IS NOT NULL)
                    """)
        except BaseException:
            await engine.dispose()
            raise
        return cls(engine)

    async def register(
        self, message: IncomingMessage, description: str, projects: dict[str, str], notice: str = ""
    ) -> int | None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            existing = await conn.exec_driver_sql(
                "SELECT task_id FROM processed_updates WHERE update_id = ?",
                (message.update_id,),
            )
            if row := existing.first():
                return row.task_id
            await self.save_topic_update(conn, message)
            if (await conn.exec_driver_sql("SELECT notes FROM topic_modes WHERE chat_id=? AND thread_id=?",
                                           (message.chat_id, message.thread_id))).scalar():
                return None
            return await self.finish_registration(conn, message, description, projects, notice)

    async def finish_registration(self, conn, message, description, projects, notice):
        inserted = await conn.exec_driver_sql("""
            INSERT INTO tasks (chat_id, thread_id, user_id, state, description, projects, created_at,
                               start_mode, start_token)
            VALUES (?, ?, ?, 'NEW', ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ?, ?)
            ON CONFLICT(chat_id, thread_id) DO NOTHING
        """, (message.chat_id, message.thread_id, message.user_id, description,
              json.dumps(projects, ensure_ascii=False), start_modes.CHOICE, uuid4().hex))
        task = await start_modes.task_in_topic(conn, message.chat_id, message.thread_id)
        choosing = task.start_mode == start_modes.CHOICE
        reply = f"Task #{task.id} registered." + (notice if inserted.rowcount else "")
        if choosing:
            reply += " How would you like to start?"
        await conn.exec_driver_sql("""
            UPDATE processed_updates SET task_id=?,reply=?,next_attempt_at=0,markup=? WHERE update_id=?
        """, (task.id, reply, start_modes.keyboard(task.start_token) if choosing else None, message.update_id))
        return task.id

    async def select_start(self, message: IncomingMessage, token: str, choice: str,
                           settings: Settings, source_id: int) -> bool:
        if not message.is_allowed(settings.chat_id, settings.allowed_user_ids):
            return False
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            task = await start_modes.task_in_topic(conn, message.chat_id, message.thread_id)
            if (not task or not token or task.start_token != token or choice not in start_modes.LABELS
                    or await artifact_runs.job_state(conn, task.id)):
                return False
            choosing = (task.state == "NEW" and task.start_mode == start_modes.CHOICE
                        and choice in start_modes.CONVERSATIONS)
            shortcut = task.sources_ready and task.state in start_modes.CONVERSATIONS and choice == start_modes.DRAFT
            explore = None
            grant = None
            if choice == start_modes.AUTO and task.sources_ready and task.state == task.start_mode == start_modes.EXPLORE:
                explore = (await conn.exec_driver_sql("""
                    SELECT run_id, markup FROM draft_events WHERE run_id=(
                        SELECT run_id FROM draft_runs WHERE task_id=? AND stage='EXPLORE' ORDER BY rowid DESC LIMIT 1
                    ) AND message_id=? AND kind LIKE 'conversation:0%' AND markup IS NOT NULL
                """, (task.id, source_id))).first()
                if not (explore and f"start:{token}:AUTO" in explore.markup):
                    return False
                grant = await automation.grant(conn, task.id)
                if grant and not await automation.authorized(conn, task.id, settings):
                    return False
                shortcut = True
            if not (choosing or shortcut):
                return False
            if (await start_modes.pending(conn, task.id)
                    or (await conn.exec_driver_sql("SELECT missing FROM task_topics WHERE id=?", (task.id,))).scalar()
                    or not await self.save_topic_update(conn, message, automation.ON if explore else "",
                                                        task_id=task.id)):
                return False
            if explore:
                grant_id = grant.id if grant else await automation.enable(conn, task.id, message.user_id)
                await conn.exec_driver_sql("UPDATE draft_runs SET automation_id=? WHERE run_id=?",
                                           (grant_id, explore.run_id))
                choice = start_modes.DRAFT
            ready = task.sources_ready and choice in start_modes.CONVERSATIONS
            if ready:
                queued = await start_modes.enqueue(conn, task.id, choice)
                reply = f"{start_modes.LABELS[choice]} is queued." if queued else "Ask is on. Send a question in this topic."
                await conn.exec_driver_sql("UPDATE processed_updates SET reply = ?, next_attempt_at = 0 WHERE update_id = ?",
                                           (reply, message.update_id))
            await start_modes.queue_preparation(conn, task.id, choice, ready=ready)
            if choice in start_modes.CONVERSATIONS:
                await conn.exec_driver_sql("UPDATE topic_modes SET notes = 0 WHERE chat_id = ? AND thread_id = ?",
                                           (message.chat_id, message.thread_id))
            return True

    async def task(self, chat_id: int, thread_id: int, *, settings: Settings | None = None) -> Task | None:
        async with self.engine.connect() as conn:
            result = await conn.exec_driver_sql(
                """SELECT tasks.id, tasks.state, description, projects, created_at, latest_failure, start_mode, start_token,
                          (SELECT state FROM draft_runs WHERE task_id = tasks.id AND stage = 'SPEC_DRAFTING'
                           ORDER BY rowid DESC LIMIT 1) AS drafting,
                          EXISTS(SELECT 1 FROM draft_events e WHERE e.kind = 'question' AND e.message_id IS NOT NULL
                                 AND e.run_id = (SELECT run_id FROM draft_runs WHERE task_id = tasks.id
                                                 AND stage != 'ASK' ORDER BY rowid DESC LIMIT 1)) AS prompt_sent,
                          (SELECT MAX(revision) FROM draft_revisions WHERE task_id = tasks.id) AS revision,
                          EXISTS(SELECT 1 FROM draft_events e WHERE e.kind = 'card' AND e.message_id IS NOT NULL
                                 AND e.run_id = (SELECT run_id FROM draft_runs WHERE task_id = tasks.id
                                                 AND stage != 'ASK' ORDER BY rowid DESC LIMIT 1)) AS card_sent,
                          a.revision AS approved_revision, s.task_id IS NOT NULL AS recording_scheduled,
                          s.candidate_sha, s.commit_sha, s.commit_url,
                          i.run_id AS implementation_id, i.state AS implementation, i.context_percent,
                          (SELECT group_concat(reply,'') FROM (
                              SELECT reply FROM draft_events WHERE run_id=i.run_id
                              AND (kind='implementation' OR kind LIKE 'implementation:%') ORDER BY id
                          )) AS implementation_notice
                   FROM tasks
                   LEFT JOIN draft_approvals a ON a.task_id = tasks.id AND a.revision = (
                       SELECT MAX(revision) FROM draft_approvals WHERE task_id = tasks.id)
                   LEFT JOIN spec_recordings s ON s.task_id = a.task_id AND s.revision = a.revision
                   LEFT JOIN draft_runs i ON i.rowid = (
                       SELECT MAX(rowid) FROM draft_runs WHERE task_id = tasks.id AND stage = 'IMPLEMENTING'
                           AND revision = a.revision)
                   WHERE tasks.chat_id = ? AND tasks.thread_id = ?""",
                (chat_id, thread_id),
            )
            row = result.first()
            if row is None:
                return None
            failure = ExecutionFailure(**json.loads(row.latest_failure)) if row.latest_failure else None
            projects = json.loads(row.projects)
            verification = (await verification_runs.details(conn, row.implementation_id, settings, projects)
                            if row.implementation_id else None)
            publication = await publication_runs.details(conn, row.id)
            progress = None
            if row.state == "VERIFYING" and row.implementation_id:
                checks = await verification_runs.progress(conn, row.implementation_id)
                active = [f"{check.alias} ({'running' if check.state == 'launched' else 'queued'})"
                          for check in checks if check.state != 'passed']
                progress = f"Verification: {sum(check.state == 'passed' for check in checks)}/{len(checks)} passed"
                if active:
                    progress += " · " + ", ".join(active)
            elif row.state == "PUBLISHING":
                pending = (await conn.exec_driver_sql("""
                    SELECT alias,phase FROM publications WHERE task_id=? ORDER BY rowid
                """, (row.id,))).all()
                if pending:
                    progress = f"Publication: {sum(project.phase == 'confirmed' for project in pending)}/{len(pending)} confirmed"
                    active = [f"{project.alias} ({project.phase})" for project in pending if project.phase != 'confirmed']
                    if active:
                        progress += " · " + ", ".join(active)
            elif row.state == "CLEANING_UP":
                counts = (await conn.exec_driver_sql("""
                    SELECT COUNT(*) AS total,COALESCE(SUM(state='done'),0) AS complete
                    FROM finalization_steps WHERE task_id=?
                """, (row.id,))).one()
                if counts.total:
                    progress = f"Cleanup: {counts.complete}/{counts.total} steps complete"
            notice = row.implementation_notice
            if notice:
                notice = notice.removesuffix("\n\n" + draft_runs.context_footer(row.context_percent))
            return Task(row.id, row.state, row.description, projects, row.created_at,
                        failure, row.drafting, bool(row.prompt_sent), row.revision, bool(row.card_sent),
                        row.approved_revision, bool(row.recording_scheduled), row.candidate_sha,
                        row.commit_sha, row.commit_url, row.implementation, notice,
                        verification,
                        publication, *await artifact_runs.describe(conn, row.id),
                        start_mode=row.start_mode,
                        conversation_pending=row.state in start_modes.CONVERSATIONS and await start_modes.pending(conn, row.id),
                        progress=progress, draft_action=row.state in start_modes.CONVERSATIONS and bool(row.start_token),
                        auto_enabled=bool(await automation.grant(conn, row.id)))

    async def history(self, task_id: int) -> list[str]:
        async with self.engine.connect() as conn:
            rows = await conn.exec_driver_sql("""
                SELECT reply FROM preparation_events WHERE task_id=?
                UNION ALL SELECT e.reply FROM draft_events e JOIN draft_runs r USING(run_id) WHERE r.task_id=?
                UNION ALL SELECT reply FROM publication_events WHERE task_id=?
            """, (task_id, task_id, task_id))
            return [row.reply for row in rows]

    async def record_failure(
        self, task_id: int, stage: str, reason: str, project: str | None = None
    ) -> None:
        failure = json.dumps({"stage": stage, "reason": reason, "project": project}, ensure_ascii=False)
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("UPDATE tasks SET latest_failure = ? WHERE id = ?", (failure, task_id))

    async def claim_preparation(self) -> Preparation | None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            result = await conn.exec_driver_sql("""
                SELECT id, state, preparation_attempt, projects, start_mode FROM tasks
                WHERE state = 'PREPARING' OR (state = 'NEW' AND start_mode IS NOT 'CHOICE')
                ORDER BY state = 'NEW', id LIMIT 1
            """)
            row = result.first()
            if row is None:
                return None
            attempt = row.preparation_attempt
            if row.state == "NEW":
                attempt += 1
                await conn.exec_driver_sql(
                    "UPDATE tasks SET state = 'PREPARING', preparation_attempt = ? WHERE id = ?",
                    (attempt, row.id),
                )
            return Preparation(row.id, attempt, json.loads(row.projects), row.start_mode or start_modes.DRAFT)

    async def project_bases(self, task_id: int) -> dict[str, ProjectBase]:
        async with self.engine.connect() as conn:
            rows = await conn.exec_driver_sql(
                """SELECT alias, url, branch, sha, verification_image, verification_command
                   FROM project_bases WHERE task_id = ?""", (task_id,),
            )
            return {alias: ProjectBase(*fields) for alias, *fields in rows}

    async def save_base(self, task_id: int, alias: str, base: ProjectBase, *,
                        profile: str | None = None) -> ProjectBase:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql(
                """INSERT INTO project_bases
                   (task_id, alias, url, branch, sha, verification_image, verification_command)
                   VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(task_id, alias) DO UPDATE SET
                   verification_image = excluded.verification_image,
                   verification_command = excluded.verification_command""",
                (task_id, alias, base.url, base.branch, base.sha,
                 base.verification_image, base.verification_command),
            )
            if profile:
                await conn.exec_driver_sql("""
                    INSERT INTO verification_profiles(task_id, alias, snapshot) VALUES (?, ?, ?)
                    ON CONFLICT(task_id, alias) DO UPDATE SET snapshot=excluded.snapshot
                """, (task_id, alias, profile))
            else:
                await conn.exec_driver_sql("DELETE FROM verification_profiles WHERE task_id=? AND alias=?",
                                           (task_id, alias))
            result = await conn.exec_driver_sql(
                """SELECT url, branch, sha, verification_image, verification_command
                   FROM project_bases WHERE task_id = ? AND alias = ?""", (task_id, alias),
            )
            return ProjectBase(*result.one())

    async def finish_preparation(self, job: Preparation, failure: ExecutionFailure | None) -> None:
        async with self.engine.begin() as conn:
            where = "WHERE id = ? AND state = 'PREPARING' AND preparation_attempt = ?"
            key = (job.task_id, job.attempt)
            state = 'SPEC_DRAFTING' if job.mode == start_modes.DRAFT else job.mode
            if failure is None:
                changed = await conn.exec_driver_sql("UPDATE tasks SET state = ?, sources_ready = 1 " + where, (state, *key))
                notice = {start_modes.DRAFT: DRAFTING_NOTICE,
                          start_modes.EXPLORE: "The workspace is ready. Exploration is queued.",
                          start_modes.ASK: "The workspace is ready. The first Ask turn is queued."}[job.mode]
                reply = f"Task #{job.task_id} · {display(state, job.mode)}\n{notice}"
            else:
                details = json.dumps({"stage": failure.stage, "reason": failure.reason, "project": failure.project})
                changed = await conn.exec_driver_sql(
                    "UPDATE tasks SET state = 'FAILED', latest_failure = ? " + where, (details, *key),
                )
                project = f" ({failure.project})" if failure.project is not None else ""
                reply = f"Task #{job.task_id} failed during PREPARING{project}: {failure.reason}"
                if job.mode in start_modes.CONVERSATIONS:
                    reply += " Use /retry to resume the selected mode."
            if not changed.rowcount:
                return
            if failure is None:
                if job.mode == start_modes.DRAFT:
                    await draft_runs.enqueue_initial(conn, job.task_id)
                else:
                    await start_modes.enqueue(conn, job.task_id, job.mode)
            await conn.exec_driver_sql(
                "INSERT INTO preparation_events (task_id, attempt, reply) VALUES (?, ?, ?)",
                (*key, reply),
            )
        if failure is None:
            log.info("Task #%s: PREPARING → %s", job.task_id, state)

    async def retry_task(self, message: IncomingMessage, registration_hint: str, settings: Settings) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            inserted = await conn.exec_driver_sql(
                """INSERT INTO processed_updates (update_id, chat_id, thread_id, reply)
                   VALUES (?, ?, ?, ?) ON CONFLICT(update_id) DO NOTHING""",
                (message.update_id, message.chat_id, message.thread_id, registration_hint),
            )
            if not inserted.rowcount:
                return
            result = await conn.exec_driver_sql(
                "SELECT id, state, start_mode, latest_failure FROM tasks WHERE chat_id = ? AND thread_id = ?",
                (message.chat_id, message.thread_id),
            )
            task = result.first()
            if task is None:
                return
            if await artifact_runs.job_state(conn, task.id):
                await conn.exec_driver_sql("UPDATE processed_updates SET reply=? WHERE update_id=?",
                                           ("Task execution cannot be retried after artifact deletion was accepted. "
                                            "Use /delete to inspect or retry cleanup.", message.update_id))
                return
            stage = json.loads(task.latest_failure)["stage"] if task.latest_failure else None
            if (task.state == "FAILED" and task.start_mode in start_modes.CONVERSATIONS
                    and (await conn.exec_driver_sql("SELECT notes FROM topic_modes WHERE chat_id=? AND thread_id=?",
                                                    (message.chat_id, message.thread_id))).scalar()):
                reply = "Turn off /notes before retrying the conversation."
            elif task.state == "FAILED" and stage == "PREPARING":
                await conn.exec_driver_sql(
                    """UPDATE tasks SET state = 'PREPARING', preparation_attempt = preparation_attempt + 1
                       WHERE id = ?""", (task.id,),
                )
                reply = f"Resuming preparation for task #{task.id}."
            elif task.state == "FAILED" and stage == "PUBLISHING":
                reply = await publication_runs.retry(conn, task.id)
            elif task.state == "VERIFYING" or (task.state == "FAILED" and stage == "VERIFYING"):
                reply = await verification_runs.retry(conn, task.id, task.state == "FAILED")
            elif task.state == "IMPLEMENTING":
                if await draft_runs.enqueue_implementation(conn, task.id):
                    reply = f"Implementation queued for task #{task.id}."
                else:
                    reply = f"No new implementation scheduled for task #{task.id}. Use /details to inspect progress."
            elif task.state == "FAILED" and stage in {"SPEC_DRAFTING", "IMPLEMENTING", start_modes.EXPLORE}:
                label = {"IMPLEMENTING": "Implementation", "SPEC_DRAFTING": "Specification drafting",
                         start_modes.EXPLORE: "Exploration"}[stage]
                if await draft_runs.retry_failure(conn, task.id, stage):
                    reply = f"{label} queued again for task #{task.id}."
                else:
                    reply = f"Task #{task.id} failed during {stage}. Use /details to inspect the failure."
            elif task.state == "RECORDING_SPEC" or (task.state == "FAILED" and stage == "RECORDING_SPEC"):
                reply = await spec_recordings.retry(conn, task.id, task.state == "FAILED", settings)
            elif task.state == "SPEC_DRAFTING":
                if await draft_runs.enqueue_initial(conn, task.id):
                    reply = f"Specification drafting queued for task #{task.id}."
                else:
                    reply = f"Drafting has already been scheduled for task #{task.id}."
            elif task.state == "NEW" and task.start_mode == start_modes.CHOICE:
                reply = f"Task #{task.id} is NEW and waiting for a start selection. {start_modes.CHOOSE}"
            elif task.state == start_modes.ASK:
                reply = "Resend your question to retry a failed Ask turn."
            elif task.state == "DECLINED":
                reply = f"Task #{task.id} is DECLINED and cannot be retried. Use /delete to clean up artifacts."
            else:
                state = f"FAILED during {stage}" if task.state == "FAILED" and stage else task.state
                reply = f"Task #{task.id} is {state}. Use /retry after a preparation, exploration, drafting, recording, implementation, verification or publication failure."
            await conn.exec_driver_sql(
                "UPDATE processed_updates SET reply = ?, task_id = ? WHERE update_id = ?",
                (reply, task.id, message.update_id),
            )

    async def route_topic_text(self, message: IncomingMessage, message_id: int, reply_to: int | None) -> bool:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            mode = (await conn.exec_driver_sql("SELECT notes, ask FROM topic_modes WHERE chat_id=? AND thread_id=?",
                                               (message.chat_id, message.thread_id))).first()
            if mode and mode.notes:
                await self.save_topic_update(conn, message)
                return True
            if has_repos_header(message.text):
                return False
            if (await conn.exec_driver_sql("SELECT 1 FROM processed_updates WHERE update_id=?",
                                           (message.update_id,))).first():
                return True
            task = await start_modes.task_in_topic(conn, message.chat_id, message.thread_id)
            if task is None:
                return False
            if not message.text.strip():
                await self.save_topic_update(conn, message)
                return True
            prompts = await topic_prompts.current(conn, message.chat_id, message.thread_id)
            target = topic_prompts.TARGET.fullmatch(message.text.strip())
            known = await topic_prompts.known_reply(conn, message.chat_id, reply_to) if reply_to else None
            if (known and known.kind.startswith("conversation:") and known.task_id == task.id
                    and known.stage == task.state):
                known = None
            explicit_reply = bool(known or (reply_to and prompts))
            if target or explicit_reply:
                candidates = [prompt for prompt in prompts
                              if (not target or topic_prompts.identifier(prompt.run_id) == target[1].lower())
                              and (not explicit_reply or prompt.message_id == reply_to)]
            else:
                candidates = prompts
            if len(candidates) == 1 and (not target or target[2].strip()):
                prompt = candidates[0]
                answer = replace(message, text=target[2].strip()) if target else message
                if prompt.kind == "repair":
                    return await spec_repair_runs.answer(conn, self, answer, prompt.message_id)
                if prompt.kind == "rebase":
                    return await rebase_runs.answer(conn, answer, prompt.message_id)
                await self.continue_draft(conn, answer, prompt)
                return True
            if len(candidates) > 1 and not target and not explicit_reply:
                identifiers = ", ".join(f"{prompt.label} ({topic_prompts.identifier(prompt.run_id)})"
                                        for prompt in candidates)
                await self.save_topic_update(conn, message,
                                             f"More than one question is waiting ({identifiers}). Use answer <id>: <text>.",
                                             task_id=task.id)
                return True
            review = (await conn.exec_driver_sql("""
                SELECT t.id,r.run_id,r.stage,NULL AS reply FROM tasks t JOIN draft_runs r ON r.task_id=t.id
                WHERE t.id=? AND t.state='WAITING_APPROVAL'
                AND r.run_id=(SELECT run_id FROM draft_runs WHERE task_id=t.id AND stage!='ASK' ORDER BY rowid DESC LIMIT 1)
                AND EXISTS (SELECT 1 FROM draft_events e WHERE e.run_id=r.run_id AND e.message_id IS NOT NULL
                            AND e.kind IN ('summary','card'))
            """, (task.id,))).first() if task.state == "WAITING_APPROVAL" else None
            if target or (explicit_reply and (not review or not known or known.run_id != review.run_id or prompts)):
                await self.save_topic_update(conn, message, "That question or review is unavailable.", task_id=task.id)
                return True
            if (task.state in (*start_modes.CONVERSATIONS, start_modes.LEAVING)
                    or task.state == "NEW" and task.start_mode == start_modes.CHOICE):
                if task.state == start_modes.LEAVING:
                    await self.save_topic_update(conn, message, "The conversation is ending. Wait for the start choices.")
                elif task.start_mode == start_modes.CHOICE:
                    await self.save_topic_update(conn, message, f"Task #{task.id} is already registered. {start_modes.CHOOSE}",
                                                 task_id=task.id,
                                                 markup=start_modes.keyboard(task.start_token))
                elif (message.text.strip() and not await artifact_runs.job_state(conn, task.id)
                      and await self.save_topic_update(conn, message, task_id=task.id)):
                    await conn.exec_driver_sql("UPDATE tasks SET start_token = NULL WHERE id = ?", (task.id,))
                    await start_modes.enqueue(conn, task.id, task.state, message.text, message_id)
                return True
            if mode and mode.ask:
                review = await draft_runs.current_question_review(conn, message.chat_id, message.thread_id)
                if review is None:
                    await self.save_topic_update(conn, message, "The review or task conversation is no longer available.")
                elif await self.save_topic_update(conn, message, task_id=review.id):
                    await draft_runs.enqueue_question(conn, review, message.text, message_id)
                return True
            if review:
                await self.continue_draft(conn, message, review, feedback=True)
            return review is not None

    async def continue_draft(self, conn, message, prompt, *, feedback=False):
        task_id = prompt.id
        if feedback and await draft_runs.questions_pending(conn, task_id):
            await self.save_topic_update(conn, message, draft_runs.ASK_PENDING, task_id=task_id)
        elif await self.save_topic_update(conn, message, f"Continuing specification drafting for task #{task_id}.",
                                          task_id=task_id):
            reopening = prompt.stage == "IMPLEMENTING"
            text = (f"Implementation clarification:\n{prompt.reply}\nMember's decision:\n{message.text}"
                    if reopening else message.text)
            if not await draft_runs.enqueue_continuation(conn, task_id, text, source_run=prompt.run_id,
                                                         member_update=message.update_id, member_user=message.user_id,
                                                         reopening=reopening):
                raise RuntimeError("Current drafting prompt has no resumable session.")
            await conn.exec_driver_sql("UPDATE tasks SET state = 'SPEC_DRAFTING' WHERE id = ?", (task_id,))
            if feedback:
                await self.retire_button(conn, prompt.run_id)

    @staticmethod
    async def retire_button(conn: AsyncConnection, run_id: str) -> None:
        await conn.exec_driver_sql(
            "INSERT INTO draft_events(run_id, kind, reply) VALUES (?, 'retire_card', '') ON CONFLICT(run_id, kind) DO NOTHING", (run_id,)
        )

    async def revision_delivery(self, event_id: int):
        async with self.engine.connect() as conn:
            return (await conn.exec_driver_sql("""
                SELECT v.task_id, v.revision, v.approval_key, v.sha256, v.archive, target.message_id,
                       (t.state = 'WAITING_APPROVAL'
                        AND v.run_id = (SELECT run_id FROM draft_runs WHERE task_id = t.id AND stage != 'ASK'
                                        ORDER BY rowid DESC LIMIT 1)
                        AND NOT EXISTS (SELECT 1 FROM draft_approvals a
                                        WHERE a.task_id = v.task_id AND a.revision = v.revision)) AS pending,
                       NOT EXISTS (SELECT 1 FROM draft_approvals a WHERE a.task_id=v.task_id
                                   AND a.revision>=v.revision) AS readable
                FROM draft_events e JOIN draft_revisions v ON v.run_id = e.run_id
                JOIN tasks t ON t.id = v.task_id
                JOIN draft_events target ON target.run_id = v.run_id
                    AND target.kind = CASE WHEN e.kind = 'retire' THEN 'snapshot' ELSE 'card' END
                WHERE e.id = ?
            """, (event_id,))).one()

    async def read_revision(self, chat_id: int, topic: int, message_id: int, key: str, *, opening: bool):
        async with self.engine.connect() as conn:
            return (await conn.exec_driver_sql("""
                SELECT v.*, (SELECT approval_key FROM draft_revisions p WHERE p.task_id = v.task_id
                             AND p.revision < v.revision ORDER BY p.revision DESC LIMIT 1) AS previous_key
                FROM draft_revisions v JOIN tasks t ON t.id = v.task_id
                WHERE t.chat_id = ? AND t.thread_id = ? AND v.approval_key = ?
                  AND ((? AND NOT EXISTS (SELECT 1 FROM draft_approvals a
                                           WHERE a.task_id=t.id AND a.revision>=v.revision)
                    AND EXISTS (SELECT 1 FROM draft_events
                                      WHERE run_id = v.run_id AND kind = 'card' AND message_id = ?))
                    OR (NOT ? AND EXISTS (SELECT 1 FROM revision_readers
                                          WHERE task_id = t.id AND message_id = ? AND NOT closing)))
            """, (chat_id, topic, key, opening, message_id, opening, message_id))).first()

    async def track_reader(self, task_id: int, chat_id: int, topic: int, message_id: int, sent_at: int,
                           revision: int) -> None:
        async with self.engine.begin() as conn:
            await self._track(conn, chat_id, topic, message_id, sent_at)
            await conn.exec_driver_sql("""
                INSERT INTO revision_readers(task_id,message_id,closing,next_attempt_at)
                SELECT ?,?,closed,CASE WHEN closed THEN 0 END FROM
                    (SELECT EXISTS (SELECT 1 FROM draft_approvals WHERE task_id=? AND revision>=?) AS closed)
                WHERE true ON CONFLICT DO NOTHING
            """, (task_id, message_id, task_id, revision))

    async def close_reader(self, chat_id: int, topic: int, message_id: int) -> bool:
        async with self.engine.begin() as conn:
            result = await conn.exec_driver_sql("""
                UPDATE revision_readers SET closing=1,next_attempt_at=0 WHERE NOT closing AND message_id=?
                AND task_id=(SELECT id FROM tasks WHERE chat_id=? AND thread_id=?)
            """, (message_id, chat_id, topic))
            return bool(result.rowcount)

    async def approve(self, update_id: int | None, user_id: int | None, chat_id: int, topic: int,
                      message_id: int | None, key: str | None, settings: Settings) -> bool | str:
        if update_id is not None and (chat_id != settings.chat_id or topic <= 1 or user_id not in settings.allowed_user_ids):
            return False
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            automatic = update_id is None
            review = (await conn.exec_driver_sql("""
                SELECT v.task_id, v.revision, v.run_id, v.sha256, v.archive, v.approval_key FROM draft_revisions v
                JOIN tasks t ON t.id = v.task_id JOIN draft_events e ON e.run_id = v.run_id
                WHERE t.chat_id = ? AND t.thread_id = ? AND t.state = 'WAITING_APPROVAL'
                  AND e.kind = 'card'
                  AND (? OR (e.message_id = ? AND v.approval_key = ?))
                  AND v.revision = (SELECT MAX(revision) FROM draft_revisions WHERE task_id = t.id)
                  AND v.run_id = (SELECT run_id FROM draft_runs WHERE task_id = t.id AND stage != 'ASK'
                                  ORDER BY rowid DESC LIMIT 1)
            """, (chat_id, topic, automatic, message_id, key))).first()
            if review is None or binding(review.run_id, review.revision, review.sha256) != review.approval_key:
                return False
            grant = None
            if automatic:
                grant = await automation.authorized(conn, review.task_id, settings)
                if not grant or await artifact_runs.job_state(conn, review.task_id):
                    return False
                user_id = grant.user_id
            try:
                if None in snapshot_files(review.archive, review.sha256).values():
                    return False
            except RevisionError:
                return False
            if await draft_runs.questions_pending(conn, review.task_id):
                if automatic:
                    return False
                incoming = IncomingMessage(update_id, chat_id, topic, user_id, "")
                if await self.save_topic_update(conn, incoming, draft_runs.ASK_PENDING, task_id=review.task_id):
                    return draft_runs.ASK_PENDING
                return False
            notice = f"Task #{review.task_id} · Spec\nRevision v{review.revision} approved"
            if automatic:
                await conn.exec_driver_sql("INSERT INTO draft_events(run_id,kind,reply) VALUES (?, 'auto_approval', ?)",
                                           (review.run_id, notice + " automatically."))
            else:
                incoming = IncomingMessage(update_id, chat_id, topic, user_id, "")
                if not await self.save_topic_update(conn, incoming, notice + ".", task_id=review.task_id):
                    return False
            await conn.exec_driver_sql("""
                INSERT INTO draft_approvals(task_id, revision, sha256, user_id, automation_id) VALUES (?, ?, ?, ?, ?)
            """, (review.task_id, review.revision, review.sha256, user_id, grant.id if grant else None))
            await conn.exec_driver_sql(
                "UPDATE tasks SET state = 'RECORDING_SPEC' WHERE id = ?", (review.task_id,)
            )
            await spec_recordings.enqueue(conn, review.task_id, review.revision, settings)
            await conn.exec_driver_sql("""
                INSERT INTO draft_events(run_id,kind,reply) SELECT e.run_id,'retire_card',''
                FROM draft_events e JOIN draft_runs r USING(run_id) WHERE r.task_id=? AND e.kind='card'
                AND e.message_id IS NOT NULL
                ON CONFLICT(run_id,kind) DO UPDATE SET next_attempt_at=0
            """, (review.task_id,))
            await conn.exec_driver_sql("""
                UPDATE revision_readers SET closing=1,next_attempt_at=0 WHERE task_id=? AND NOT closing
            """, (review.task_id,))
            return True

    async def check_auto_approvals(self, settings: Settings) -> None:
        async with self.engine.connect() as conn:
            topics = (await conn.exec_driver_sql("""
                SELECT t.thread_id FROM tasks t JOIN automation_grants g ON g.task_id=t.id
                WHERE t.chat_id=? AND t.state='WAITING_APPROVAL' AND g.disabled_at IS NULL
            """, (settings.chat_id,))).scalars().all()
        for topic in topics:
            await self.approve(None, None, settings.chat_id, topic, None, None, settings)

    async def toggle_auto(self, message: IncomingMessage, settings: Settings) -> None:
        if message.access_denial_reason(settings.chat_id, settings.allowed_user_ids, allow_general=True):
            return
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            task = (await start_modes.task_in_topic(conn, message.chat_id, message.thread_id)
                    if (message.thread_id or 0) > 1 else None)
            if not task or (await conn.exec_driver_sql("SELECT missing FROM task_topics WHERE id=?", (task.id,))).scalar():
                await self.save_topic_update(conn, message, automation.SCOPE)
                return
            grant = await automation.grant(conn, task.id)
            reply = ("Automation: off. No new automatic actions will start; already admitted work is not canceled."
                     if grant else automation.ON)
            if not await self.save_topic_update(conn, message, reply, task_id=task.id):
                return
            if grant:
                await conn.exec_driver_sql("UPDATE automation_grants SET disabled_at=CURRENT_TIMESTAMP WHERE id=?", (grant.id,))
            else:
                await automation.enable(conn, task.id, message.user_id)

    async def was_processed(self, update_id: int) -> bool:
        async with self.engine.connect() as conn:
            result = await conn.exec_driver_sql(
                "SELECT 1 FROM processed_updates WHERE update_id = ?",
                (update_id,),
            )
            return result.first() is not None

    async def forum_model(self, chat_id: int, settings: Settings) -> str:
        async with self.engine.connect() as conn:
            return await draft_runs.effective_model(conn, chat_id, settings)

    async def select_model(self, update_id: int, chat_id: int, model: str) -> bool:
        async with self.engine.begin() as conn:
            inserted = await conn.exec_driver_sql("""
                INSERT INTO processed_updates(update_id, chat_id, thread_id, reply, next_attempt_at)
                VALUES (?, ?, 1, '', NULL) ON CONFLICT(update_id) DO NOTHING
            """, (update_id, chat_id))
            if not inserted.rowcount:
                return False
            await conn.exec_driver_sql("""
                INSERT INTO forum_models(chat_id, model) VALUES (?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET model = excluded.model
            """, (chat_id, model))
            return True

    async def queue_reply(self, message: IncomingMessage, text: str, *, markup: str | None = None,
                          literal: bool = False) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql(
                """
                INSERT INTO processed_updates (update_id, chat_id, thread_id, reply, markup, literal)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(update_id) DO NOTHING
            """,
                (message.update_id, message.chat_id, message.thread_id or 1, text, markup, literal),
            )

    async def next_reply(self, now: int) -> PendingReply | None:
        async with self.engine.connect() as conn:
            await conn.exec_driver_sql("BEGIN")
            result = await conn.exec_driver_sql(
                """
                SELECT id, chat_id, thread_id, reply, event, markup, reply_to, NULL AS generation,
                       CASE WHEN event='command' THEN (SELECT literal FROM processed_updates WHERE update_id=id)
                            ELSE 0 END AS literal FROM (
                    SELECT update_id AS id, chat_id, thread_id, reply, 'command' AS event, next_attempt_at, markup,
                           NULL AS reply_to
                    FROM processed_updates WHERE next_attempt_at <= ?
                    UNION ALL
                    SELECT p.id,u.chat_id,u.thread_id,p.reply,'usage_page',p.next_attempt_at,NULL,NULL
                    FROM usage_pages p JOIN processed_updates u USING(update_id)
                    WHERE p.next_attempt_at <= ? AND u.next_attempt_at IS NULL AND NOT EXISTS (
                        SELECT 1 FROM usage_pages prior WHERE prior.update_id=p.update_id AND prior.id<p.id
                        AND prior.next_attempt_at IS NOT NULL)
                    UNION ALL
                    SELECT e.id, t.chat_id, t.thread_id, e.reply, 'preparation', e.next_attempt_at, NULL, NULL
                    FROM preparation_events e JOIN tasks t ON t.id = e.task_id
                    WHERE e.next_attempt_at <= ?
                    UNION ALL
                    SELECT e.id, t.chat_id, t.thread_id, e.reply, 'artifact', e.next_attempt_at, e.markup, NULL
                    FROM artifact_events e JOIN tasks t ON t.id=e.task_id WHERE e.next_attempt_at <= ?
                    UNION ALL
                    SELECT e.id, t.chat_id, t.thread_id, e.reply, 'publication', e.next_attempt_at, e.markup, NULL
                    FROM publication_events e JOIN tasks t ON t.id=e.task_id WHERE e.next_attempt_at <= ?
                    UNION ALL
                    SELECT e.id, t.chat_id, t.thread_id, e.reply, 'release', e.next_attempt_at, e.markup, NULL
                    FROM release_events e JOIN tasks t ON t.id=e.task_id WHERE e.next_attempt_at <= ?
                    UNION ALL
                    SELECT e.task_id,t.chat_id,t.thread_id,'','release_progress',e.next_attempt_at,NULL,e.message_id
                    FROM release_progress e JOIN tasks t ON t.id=e.task_id
                    WHERE e.next_attempt_at <= ? AND e.retry_at <= ? AND t.state!='DECLINED'
                      AND NOT EXISTS (SELECT 1 FROM publication_events p WHERE p.task_id=e.task_id
                                      AND p.next_attempt_at IS NOT NULL)
                    UNION ALL
                    SELECT e.task_id,t.chat_id,t.thread_id,'','release_cleanup',e.next_attempt_at,NULL,e.message_id
                    FROM cleanup_announcements e JOIN tasks t ON t.id=e.task_id WHERE e.next_attempt_at <= ?
                    UNION ALL
                    SELECT reader.rowid,t.chat_id,t.thread_id,'','close_reader',reader.next_attempt_at,NULL,reader.message_id
                    FROM revision_readers reader JOIN tasks t ON t.id=reader.task_id WHERE reader.next_attempt_at <= ?
                    UNION ALL
                    SELECT e.id, r.chat_id, r.thread_id, e.reply, 'rollback', e.next_attempt_at, e.markup, NULL
                    FROM rollback_events e JOIN rollbacks r USING(token)
                    WHERE e.next_attempt_at <= ?
                    UNION ALL
                    SELECT e.id, t.chat_id, t.thread_id, e.reply,
                           CASE WHEN r.stage = 'ASK' THEN 'ask'
                                WHEN r.stage IN ('EXPLORE','PRE_DRAFT_ASK') THEN 'conversation'
                                ELSE e.kind END, e.next_attempt_at, e.markup,
                           CASE WHEN e.kind != 'chooser' THEN r.reply_to END
                    FROM draft_events e JOIN draft_runs r ON r.run_id = e.run_id JOIN tasks t ON t.id = r.task_id
                    WHERE e.next_attempt_at <= ?
                      AND e.kind != 'context'
                      AND (r.stage NOT IN ('ASK','EXPLORE','PRE_DRAFT_ASK') OR NOT EXISTS (
                          SELECT 1 FROM draft_runs earlier JOIN draft_events part ON part.run_id = earlier.run_id
                          WHERE earlier.task_id = t.id AND (earlier.stage = r.stage OR
                                earlier.stage IN ('EXPLORE','PRE_DRAFT_ASK') AND r.stage IN ('EXPLORE','PRE_DRAFT_ASK'))
                            AND (earlier.rowid < r.rowid OR (earlier.rowid = r.rowid AND part.kind != 'chooser'
                                 AND (part.id < e.id OR e.kind = 'chooser')))
                            AND part.next_attempt_at IS NOT NULL))
                      AND NOT EXISTS (SELECT 1 FROM draft_events part WHERE part.run_id=r.run_id
                          AND part.id<e.id AND part.next_attempt_at IS NOT NULL AND instr(e.kind,':')>0
                          AND (part.kind=substr(e.kind,1,instr(e.kind,':')-1)
                               OR part.kind LIKE substr(e.kind,1,instr(e.kind,':'))||'%'))
                      AND (e.kind != 'card' OR EXISTS (
                          SELECT 1 FROM draft_events summary WHERE summary.run_id = r.run_id
                          AND summary.kind = 'summary' AND summary.message_id IS NOT NULL
                          AND NOT EXISTS (SELECT 1 FROM draft_events part WHERE part.run_id=r.run_id
                                          AND part.kind LIKE 'summary:%' AND part.next_attempt_at IS NOT NULL)))
                      AND (e.kind != 'retire_card' OR EXISTS (
                          SELECT 1 FROM draft_events card WHERE card.run_id = r.run_id
                          AND card.kind = 'card' AND card.message_id IS NOT NULL))
                    UNION ALL
                    SELECT r.update_id, t.chat_id, 1, r.reply, 'receipt', r.next_attempt_at, NULL, NULL
                    FROM cleanup_receipts r JOIN tasks t ON t.id=r.task_id WHERE r.next_attempt_at <= ?
                ) AS outgoing
                WHERE NOT EXISTS (SELECT 1 FROM missing_topics m WHERE m.chat_id=outgoing.chat_id
                                  AND m.thread_id=outgoing.thread_id)
                ORDER BY next_attempt_at, event IN ('artifact','publication'), event = 'conversation',
                         event IN ('release','release_cleanup'), event, id LIMIT 1
            """,
                (now,) * 13,
            )
            row = result.first()
            reply = PendingReply(*row) if row else None
            if reply and reply.source == "release_progress":
                progress = await release_progress.load(conn, reply.id, now)
                generation = (await conn.exec_driver_sql(
                    "SELECT generation FROM release_progress WHERE task_id=?", (reply.id,))).scalar_one()
                markup = json.dumps(dict(inline_keyboard=progress.buttons()))
                return replace(reply, generation=generation, text=progress.render(), markup=markup,
                               refresh_at=now + release_progress.TICK if progress.admitted else None)
            if reply and reply.source == "release_cleanup":
                generation, text, markup = await finalization_runs.announcement(conn, reply.id)
                return replace(reply, generation=generation, text=text, markup=markup)
            return reply

    @staticmethod
    async def _schedule_reply(conn: AsyncConnection, reply: PendingReply, timestamp: int | None) -> None:
        if reply.source == "preparation":
            sql = "UPDATE preparation_events SET next_attempt_at = ? WHERE id = ?"
        elif reply.source == "publication":
            sql = "UPDATE publication_events SET next_attempt_at = ? WHERE id = ?"
        elif reply.source == "artifact":
            sql = "UPDATE artifact_events SET next_attempt_at = ? WHERE id = ?"
        elif reply.source == "release":
            sql = "UPDATE release_events SET next_attempt_at = ? WHERE id = ?"
        elif reply.source == "release_progress":
            await conn.exec_driver_sql("""
                UPDATE release_progress SET retry_at=COALESCE(?,0),
                    next_attempt_at=CASE WHEN ? IS NULL THEN NULL ELSE 0 END
                WHERE task_id=? AND message_id IS ?
            """, (timestamp, timestamp, reply.id, reply.reply_to))
            return
        elif reply.source == "release_cleanup":
            await conn.exec_driver_sql("""
                UPDATE cleanup_announcements SET next_attempt_at=?
                WHERE task_id=? AND (generation=? OR ? IS NOT NULL)
            """, (timestamp, reply.id, reply.generation, timestamp))
            return
        elif reply.source == "rollback":
            sql = "UPDATE rollback_events SET next_attempt_at = ? WHERE id = ?"
        elif reply.source == "receipt":
            sql = "UPDATE cleanup_receipts SET next_attempt_at = ? WHERE update_id = ?"
        elif reply.source == "command":
            sql = "UPDATE processed_updates SET next_attempt_at = ? WHERE update_id = ?"
        elif reply.source == "usage_page":
            sql = "UPDATE usage_pages SET next_attempt_at=? WHERE id=?"
        elif reply.source == "close_reader":
            if timestamp is None:
                await conn.exec_driver_sql("DELETE FROM revision_readers WHERE rowid=?", (reply.id,))
                return
            sql = "UPDATE revision_readers SET next_attempt_at=? WHERE rowid=?"
        else:
            sql = "UPDATE draft_events SET next_attempt_at = ? WHERE id = ?"
        await conn.exec_driver_sql(sql, (timestamp, reply.id))

    async def set_next_attempt(self, reply: PendingReply, timestamp: int | None) -> None:
        async with self.engine.begin() as conn:
            await self._schedule_reply(conn, reply, timestamp)

    @staticmethod
    async def retire_cleanup_controls(conn, reply, message_id):
        await conn.exec_driver_sql("DELETE FROM topic_buttons WHERE task_id=? AND message_id=?", (reply.id, message_id))
        await conn.exec_driver_sql("""
            DELETE FROM spec_repair_buttons WHERE chat_id=? AND thread_id=? AND message_id=?
        """, (reply.chat_id, reply.thread_id, message_id))

    async def replace_announcement(self, reply):
        async with self.engine.begin() as conn:
            if reply.source == "release_progress":
                await conn.exec_driver_sql("""
                    UPDATE release_progress SET message_id=NULL,generation=generation+1,next_attempt_at=0,retry_at=0
                    WHERE task_id=? AND message_id=?
                """, (reply.id, reply.reply_to))
                return
            replaced = await conn.exec_driver_sql("""
                UPDATE cleanup_announcements SET message_id=NULL,delete_token=?,next_attempt_at=0
                WHERE task_id=? AND message_id=?
            """, (uuid4().hex, reply.id, reply.reply_to))
            if replaced.rowcount:
                await self.retire_cleanup_controls(conn, reply, reply.reply_to)

    async def expire_messages(self) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("DELETE FROM artifact_prompts WHERE expires<=?", (int(time()),))
            await conn.exec_driver_sql(
                "DELETE FROM topic_messages WHERE sent_at <= ?", (int(time()) - MESSAGE_LIFETIME,)
            )

    @staticmethod
    async def _track(
        conn: AsyncConnection, chat_id: int, thread_id: int, message_id: int, sent_at: int
    ) -> None:
        if thread_id >= 1 and sent_at > int(time()) - MESSAGE_LIFETIME:
            await conn.exec_driver_sql(
                """INSERT INTO topic_messages (chat_id, thread_id, message_id, sent_at)
                   VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING""",
                (chat_id, thread_id, message_id, sent_at),
            )

    async def track_message(self, chat_id: int, thread_id: int, message_id: int, sent_at: int) -> None:
        async with self.engine.begin() as conn:
            await self._track(conn, chat_id, thread_id, message_id, sent_at)

    async def finish_delivery(self, reply: PendingReply, message_id: int, sent_at: int) -> None:
        async with self.engine.begin() as conn:
            await self._track(conn, reply.chat_id, reply.thread_id, message_id, sent_at)
            if reply.source == "release_progress":
                # Adopt an initial send even if another project advanced in flight.
                # Only the current generation can acknowledge the version plans.
                delivered = (await conn.exec_driver_sql("""
                    UPDATE release_progress SET message_id=?,retry_at=0,
                        next_attempt_at=CASE WHEN generation=? THEN ? ELSE 0 END,
                        last_render=CASE WHEN generation=? THEN ? ELSE last_render END
                    WHERE task_id=? AND message_id IS ? RETURNING generation
                """, (message_id, reply.generation, reply.refresh_at, reply.generation, reply.text,
                      reply.id, reply.reply_to))).first()
                if delivered and delivered.generation == reply.generation:
                    await conn.exec_driver_sql("UPDATE release_tracks SET plan_sent=1 WHERE task_id=?", (reply.id,))
                return
            if reply.source == "release_cleanup":
                await conn.exec_driver_sql("UPDATE cleanup_announcements SET message_id=? WHERE task_id=?",
                                           (message_id, reply.id))
                await self.retire_cleanup_controls(conn, reply, message_id)
            await task_topics.bind(conn, reply, message_id)
            await release_controls.bind(conn, reply.chat_id, reply.thread_id, message_id, reply.markup, reply.text)
            await spec_repair_runs.bind(conn, reply, message_id)
            if reply.source == "release":
                await conn.exec_driver_sql("UPDATE release_events SET message_id=? WHERE id=?", (message_id, reply.id))
                await conn.exec_driver_sql("""
                    UPDATE rebase_turns SET message_id=? WHERE message_id IS NULL AND 'question:'||run_id=(
                        SELECT event_key FROM release_events WHERE id=?)
                """, (message_id, reply.id))
            elif reply.source == "publication":
                await conn.exec_driver_sql(
                    "UPDATE publication_events SET message_id = ? WHERE id = ? AND message_id IS NULL",
                    (message_id, reply.id),
                )
            elif reply.source == "command" and reply.markup:
                await conn.exec_driver_sql("""
                    UPDATE artifact_prompts SET message_id=?, expires=? WHERE update_id=? AND message_id IS NULL
                """, (message_id, sent_at + 600, reply.id))
                await conn.exec_driver_sql("""
                    UPDATE cleanup_prompts SET message_id=?, edit_pending=CASE WHEN state != 'active' THEN 1 ELSE 0 END
                    WHERE update_id=? AND message_id IS NULL
                """, (message_id, reply.id))
            elif reply.source not in {"preparation", "command", "rollback", "artifact", "release_cleanup", "receipt", "usage_page"}:
                await conn.exec_driver_sql(
                    "UPDATE draft_events SET message_id = ? WHERE id = ? AND message_id IS NULL",
                    (message_id, reply.id),
                )
                if reply.source == "card":
                    await conn.exec_driver_sql("""
                        INSERT INTO draft_events(run_id,kind,reply) SELECT v.run_id,'retire_card',''
                        FROM draft_events e JOIN draft_revisions v USING(run_id) WHERE e.id=? AND EXISTS (
                            SELECT 1 FROM draft_approvals a WHERE a.task_id=v.task_id AND a.revision>=v.revision)
                        ON CONFLICT(run_id,kind) DO UPDATE SET next_attempt_at=0
                    """, (reply.id,))
            await self._schedule_reply(conn, reply, None)

    async def queue_usage(self, message: IncomingMessage, pages: list[str]) -> None:
        async with self.engine.begin() as conn:
            inserted = await conn.exec_driver_sql("""
                INSERT INTO processed_updates(update_id,chat_id,thread_id,reply) VALUES (?,?,?,?)
                ON CONFLICT(update_id) DO NOTHING
            """, (message.update_id, message.chat_id, message.thread_id, pages[0]))
            if inserted.rowcount and len(pages) > 1:
                await conn.exec_driver_sql("INSERT INTO usage_pages(update_id,reply) VALUES (?,?)",
                                           [(message.update_id, text) for text in pages[1:]])

    async def notes_mode(self, chat_id: int, thread_id: int) -> bool:
        async with self.engine.connect() as conn:
            return bool((await conn.exec_driver_sql(
                "SELECT notes FROM topic_modes WHERE chat_id=? AND thread_id=?", (chat_id, thread_id)
            )).scalar())

    @staticmethod
    async def save_topic_update(conn: AsyncConnection, message: IncomingMessage, reply: str = "",
                                *, task_id: int | None = None, markup: str | None = None) -> bool:
        inserted = await conn.exec_driver_sql("""
            INSERT INTO processed_updates(update_id,task_id,chat_id,thread_id,reply,next_attempt_at,markup)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(update_id) DO NOTHING
        """, (message.update_id, task_id, message.chat_id, message.thread_id, reply, 0 if reply else None, markup))
        return bool(inserted.rowcount)

    async def toggle_ask(self, message: IncomingMessage, workspace_root: Path) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            coordinates = (message.chat_id, message.thread_id)
            task = await start_modes.task_in_topic(conn, *coordinates)
            if task and (task.state in start_modes.CONVERSATIONS or task.state == start_modes.LEAVING
                         or task.state == "FAILED" and task.start_mode == start_modes.EXPLORE and task.sources_ready):
                if await artifact_runs.job_state(conn, task.id):
                    await self.save_topic_update(conn, message, "Artifact cleanup was accepted. Use /delete to inspect it.")
                    return
                if task.state == start_modes.LEAVING or await start_modes.pending(conn, task.id):
                    if await self.save_topic_update(conn, message, "Returning to the start choices after accepted turns finish.", task_id=task.id):
                        await conn.exec_driver_sql("UPDATE tasks SET state = ?, start_token = NULL WHERE id = ?",
                                                   (start_modes.LEAVING, task.id))
                elif await self.save_topic_update(conn, message, start_modes.CHOOSE, task_id=task.id):
                    markup = await start_modes.choose_again(conn, task.id)
                    await conn.exec_driver_sql("UPDATE processed_updates SET markup = ? WHERE update_id = ?",
                                               (markup, message.update_id))
                return
            if task and task.state == "NEW" and task.start_mode == start_modes.CHOICE:
                await self.save_topic_update(conn, message, start_modes.CHOOSE, task_id=task.id,
                                             markup=start_modes.keyboard(task.start_token))
                return
            mode = (await conn.exec_driver_sql("SELECT notes, ask FROM topic_modes WHERE chat_id=? AND thread_id=?",
                                               coordinates)).first()
            enable = not (mode and mode.ask)
            if enable and mode and mode.notes:
                await self.save_topic_update(conn, message, "Turn off /notes before enabling /ask.")
                return
            if enable:
                review = await draft_runs.current_question_review(conn, *coordinates)
                if (review is None or review.message_id is None or not await asyncio.to_thread(
                        draft_runs.session_rollout, workspace_root, review.id, review.thread_id)):
                    await self.save_topic_update(conn, message, "Use /ask in the task topic after a draft with a "
                                                 "resumable agent conversation is posted for approval.")
                    return
            reply = ("Ask mode is on. Type a question in this topic. Turn /ask off before sending edits."
                     if enable else "Ask mode is off. Send feedback in this topic to request edits.")
            if await self.save_topic_update(conn, message, reply):
                await conn.exec_driver_sql("""
                    INSERT INTO topic_modes(chat_id,thread_id,ask) VALUES(?,?,?)
                    ON CONFLICT(chat_id,thread_id) DO UPDATE SET ask=excluded.ask
                """, (*coordinates, int(enable)))

    async def toggle_notes(self, message: IncomingMessage) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            task = await start_modes.task_in_topic(conn, message.chat_id, message.thread_id)
            if task and (task.state in (*start_modes.CONVERSATIONS, start_modes.LEAVING)
                         or task.state in {"NEW", "PREPARING"} and task.start_mode in start_modes.CONVERSATIONS):
                await self.save_topic_update(conn, message, "Use /ask to leave the conversation before enabling /notes.")
                return
            if (await conn.exec_driver_sql("SELECT ask FROM topic_modes WHERE chat_id=? AND thread_id=?",
                                          (message.chat_id, message.thread_id))).scalar():
                await self.save_topic_update(conn, message, "Turn off /ask before enabling /notes.")
                return
            inserted = await conn.exec_driver_sql("""
                INSERT INTO processed_updates(update_id,chat_id,thread_id,reply,next_attempt_at)
                VALUES(?,?,?,'',NULL) ON CONFLICT DO NOTHING
            """, (message.update_id, message.chat_id, message.thread_id))
            if not inserted.rowcount:
                return
            await conn.exec_driver_sql("""
                INSERT INTO topic_modes(chat_id,thread_id,notes) VALUES(?,?,1)
                ON CONFLICT(chat_id,thread_id) DO UPDATE SET notes=1-notes
            """, (message.chat_id, message.thread_id))
            enabled = (await conn.exec_driver_sql("SELECT notes FROM topic_modes WHERE chat_id=? AND thread_id=?",
                                                  (message.chat_id, message.thread_id))).scalar_one()
            if enabled:
                await opening_intake.discard(conn, message.chat_id, message.thread_id)
            await conn.exec_driver_sql("UPDATE processed_updates SET reply=?,next_attempt_at=0 WHERE update_id=?",
                                       ("Notes mode is on." if enabled else "Task mode is on.", message.update_id))

    async def start_cleanup(self, message: IncomingMessage, cutoff: int) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            if (await conn.exec_driver_sql("SELECT 1 FROM processed_updates WHERE update_id=?", (message.update_id,))).first():
                return
            now = int(time())
            await conn.exec_driver_sql("UPDATE cleanup_prompts SET state='expired',edit_pending=1 WHERE state='active' AND expires<=?", (now,))
            active = (await conn.exec_driver_sql("SELECT 1 FROM cleanup_prompts WHERE chat_id=? AND thread_id=? AND state='active'", (message.chat_id, message.thread_id))).first()
            if active:
                text, markup = "Resolve the existing cleanup confirmation first.", None
            else:
                text = "Permanently delete tracked messages under 48 hours old through this command?"
                markup = json.dumps({"inline_keyboard": [[{"text": "Confirm", "callback_data": f"clear:{message.update_id}:yes"}, {"text": "Cancel", "callback_data": f"clear:{message.update_id}:no"}]]})
                await conn.exec_driver_sql("INSERT INTO cleanup_prompts(update_id,chat_id,thread_id,user_id,cutoff,expires) VALUES(?,?,?,?,?,?)", (message.update_id, message.chat_id, message.thread_id, message.user_id, cutoff, now + 600))
            await conn.exec_driver_sql("INSERT INTO processed_updates(update_id,chat_id,thread_id,reply,markup) VALUES(?,?,?,?,?)", (message.update_id, message.chat_id, message.thread_id, text, markup))

    async def resolve_cleanup(self, message: IncomingMessage, prompt_id: int, action: str, message_id: int) -> str:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = (await conn.exec_driver_sql("SELECT * FROM cleanup_prompts WHERE update_id=?", (prompt_id,))).first()
            if (not row or row.state != 'active' or row.chat_id != message.chat_id or row.thread_id != message.thread_id
                    or row.user_id != message.user_id or row.message_id != message_id or action not in ('yes', 'no')):
                return "This confirmation is unavailable."
            if row.expires <= int(time()):
                await conn.exec_driver_sql("UPDATE cleanup_prompts SET state='expired',edit_pending=1 WHERE update_id=?", (prompt_id,))
                return "This confirmation expired."
            inserted = await conn.exec_driver_sql("INSERT INTO processed_updates(update_id,chat_id,thread_id,reply,next_attempt_at) VALUES(?,?,?,'',NULL) ON CONFLICT DO NOTHING", (message.update_id, message.chat_id, message.thread_id))
            if not inserted.rowcount:
                return "This confirmation is unavailable."
            await conn.exec_driver_sql("UPDATE cleanup_prompts SET state=?,edit_pending=1 WHERE update_id=?", ('confirmed' if action == 'yes' else 'cancelled', prompt_id))
            if action == 'yes':
                await conn.exec_driver_sql("INSERT INTO cleanups(update_id,cutoff) VALUES(?,?)", (prompt_id, row.cutoff))
                return "Cleanup confirmed."
            return "Cleanup cancelled."

    async def next_cleanup_prompt_edit(self):
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("UPDATE cleanup_prompts SET state='expired',edit_pending=1 WHERE state='active' AND expires<=?", (int(time()),))
            return (await conn.exec_driver_sql("""
                SELECT update_id,chat_id,message_id,state,result FROM cleanup_prompts c
                WHERE edit_pending=1 AND message_id IS NOT NULL AND edit_at<=unixepoch()
                  AND NOT EXISTS (SELECT 1 FROM missing_topics WHERE chat_id=c.chat_id AND thread_id=c.thread_id)
                ORDER BY update_id LIMIT 1
            """)).first()

    async def finish_cleanup_prompt_edit(self, update_id: int) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("UPDATE cleanup_prompts SET edit_pending=0 WHERE update_id=?", (update_id,))

    async def retry_cleanup_prompt_edit(self, update_id: int, delay: int) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("UPDATE cleanup_prompts SET edit_at=unixepoch()+? WHERE update_id=?",
                                       (delay, update_id))

    async def next_cleanup(self) -> Cleanup | None:
        async with self.engine.connect() as conn:
            result = await conn.exec_driver_sql(
                """SELECT update_id, chat_id, thread_id, cutoff, cursor, single_until, partial
                   FROM cleanups JOIN processed_updates USING (update_id)
                   WHERE retry_at <= ? AND NOT EXISTS (
                       SELECT 1 FROM missing_topics WHERE chat_id=processed_updates.chat_id
                       AND thread_id=processed_updates.thread_id)
                   ORDER BY update_id LIMIT 1""",
                (int(time()),),
            )
            row = result.first()
            return Cleanup(*row) if row else None

    async def cleanup_batch(self, job: Cleanup) -> list[int]:
        # After Telegram rejects a batch, visit its remaining IDs individually.
        limit = 1 if job.cursor < job.single_until else 100
        async with self.engine.connect() as conn:
            result = await conn.exec_driver_sql(
                """SELECT tracked.message_id FROM topic_messages tracked
                   WHERE tracked.message_id IS NOT (SELECT message_id FROM cleanup_prompts WHERE update_id=?)
                   AND tracked.chat_id = ? AND tracked.thread_id = ?
                   AND tracked.message_id > ? AND tracked.message_id <= ? AND tracked.sent_at > ?
                   ORDER BY tracked.message_id LIMIT ?""",
                (job.update_id, job.chat_id, job.thread_id, job.cursor, job.cutoff, int(time()) - MESSAGE_LIFETIME, limit),
            )
            return list(result.scalars())

    async def isolate_batch(self, job: Cleanup, last_id: int) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql(
                "UPDATE cleanups SET single_until = ? WHERE update_id = ?", (last_id, job.update_id)
            )

    async def advance_cleanup(self, job: Cleanup, ids: list[int], *, rejected: bool = False) -> None:
        async with self.engine.begin() as conn:
            if not rejected:
                await conn.exec_driver_sql("""
                    UPDATE release_messages SET history_unavailable=1,edit_at=NULL,revision=revision+1
                    WHERE chat_id=? AND thread_id=? AND message_id=? AND history_text IS NOT NULL
                """, [(job.chat_id, job.thread_id, message_id) for message_id in ids])
                # A successful cleanup may remove the only message a member can
                # answer. Reissue the active prompt after the cleanup cutoff.
                await conn.exec_driver_sql("""
                    INSERT OR IGNORE INTO retired_draft_messages(chat_id,message_id)
                    SELECT t.chat_id,e.message_id FROM draft_events e
                    JOIN draft_runs r USING(run_id) JOIN tasks t ON t.id=r.task_id
                    WHERE e.message_id=? AND t.chat_id=? AND t.thread_id=?
                      AND (e.kind IN ('question','summary','card') OR e.kind LIKE 'summary:%')
                """, [(message_id, job.chat_id, job.thread_id) for message_id in ids])
                await conn.exec_driver_sql("""
                    UPDATE draft_events SET message_id = NULL, next_attempt_at = 0
                    WHERE message_id = ? AND run_id = (
                        SELECT r.run_id FROM tasks t JOIN draft_runs r ON r.task_id = t.id
                        WHERE t.chat_id = ? AND t.thread_id = ? AND r.stage != 'ASK'
                          AND ((t.state = 'WAITING_CLARIFICATION' AND draft_events.kind = 'question')
                            OR (t.state = 'WAITING_APPROVAL' AND (draft_events.kind IN ('summary','card')
                                                                OR draft_events.kind LIKE 'summary:%')))
                        ORDER BY r.rowid DESC LIMIT 1)
                """, [(message_id, job.chat_id, job.thread_id) for message_id in ids])
                await conn.exec_driver_sql("""
                    DELETE FROM revision_readers WHERE message_id = ? AND task_id = (
                        SELECT id FROM tasks WHERE chat_id = ? AND thread_id = ?)
                """, [(message_id, job.chat_id, job.thread_id) for message_id in ids])
                await conn.exec_driver_sql(
                    "DELETE FROM topic_messages WHERE chat_id = ? AND thread_id = ? AND message_id = ?",
                    [(job.chat_id, job.thread_id, message_id) for message_id in ids],
                )
            await conn.exec_driver_sql(
                "UPDATE cleanups SET cursor = ?, partial = partial OR ? WHERE update_id = ?",
                (ids[-1], rejected, job.update_id),
            )

    async def retry_cleanup(self, job: Cleanup, delay: int) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql(
                "UPDATE cleanups SET retry_at = ?, partial = 1 WHERE update_id = ?", (int(time()) + delay, job.update_id)
            )

    async def finish_cleanup(self, job: Cleanup, reply: str) -> None:
        async with self.engine.begin() as conn:
            result = await conn.exec_driver_sql("DELETE FROM cleanups WHERE update_id = ?", (job.update_id,))
            if result.rowcount:
                updated = await conn.exec_driver_sql(
                    "UPDATE cleanup_prompts SET result=?, edit_pending=1, edit_at=0 WHERE update_id=?",
                    (reply, job.update_id),
                )
                if not updated.rowcount:
                    log.warning("Cannot edit cleanup result for update_id=%s: no confirmation was recorded", job.update_id)
