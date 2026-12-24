"""Durable state for recording approved specification snapshots."""

import json
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from .config import Settings
from .draft_runs import enqueue_implementation


@dataclass(frozen=True)
class Recording:
    task_id: int
    revision: int
    repo_url: str
    branch: str
    parent_sha: str | None
    candidate_sha: str | None
    rebuilt: bool
    attempt: int
    run_id: str
    archive: bytes
    sha256: str
    approved_at: str

    @property
    def key(self) -> tuple[int, int]:
        return self.task_id, self.revision


async def migrate(conn: AsyncConnection) -> None:
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS spec_recordings (
            task_id INTEGER NOT NULL, revision INTEGER NOT NULL,
            repo_url TEXT NOT NULL, branch TEXT NOT NULL,
            parent_sha TEXT, candidate_sha TEXT, rebuilt INTEGER NOT NULL DEFAULT 0,
            attempt INTEGER NOT NULL DEFAULT 1, commit_sha TEXT, commit_url TEXT,
            PRIMARY KEY(task_id, revision),
            FOREIGN KEY(task_id, revision) REFERENCES draft_approvals(task_id, revision)
        )
    """)


async def enqueue(conn: AsyncConnection, task_id: int, revision: int, settings: Settings) -> bool:
    result = await conn.exec_driver_sql("""
        INSERT INTO spec_recordings(task_id, revision, repo_url, branch)
        SELECT v.task_id, v.revision, COALESCE(r.meta_url, ?), COALESCE(r.meta_branch, ?)
        FROM draft_revisions v JOIN draft_runs r ON r.run_id = v.run_id
        WHERE v.task_id = ? AND v.revision = ?
        ON CONFLICT(task_id, revision) DO NOTHING
    """, (str(settings.meta_repo_url), settings.meta_repo_branch.strip(), task_id, revision))
    return bool(result.rowcount)


async def retry(conn: AsyncConnection, task_id: int, failed: bool, settings: Settings) -> str:
    approval = (await conn.exec_driver_sql("""
        SELECT a.revision, v.run_id FROM draft_approvals a JOIN draft_revisions v USING(task_id, revision)
        WHERE a.task_id = ? ORDER BY a.revision DESC LIMIT 1
    """, (task_id,))).first()
    if approval is None:
        return f"Task #{task_id} has no saved approval to record."
    inserted = await enqueue(conn, task_id, approval.revision, settings)
    if not inserted and not failed:
        return f"Specification recording has already been scheduled for task #{task_id}."
    if not inserted:
        await conn.exec_driver_sql("""
            UPDATE spec_recordings SET rebuilt = 0, attempt = attempt + 1 WHERE task_id = ? AND revision = ?
        """, (task_id, approval.revision))
    await conn.exec_driver_sql("""
        UPDATE tasks SET state = 'RECORDING_SPEC', latest_failure = NULL WHERE id = ?
    """, (task_id,))
    await conn.exec_driver_sql("""
        UPDATE draft_events SET next_attempt_at = NULL WHERE run_id = ? AND kind GLOB 'recording_failure:*'
    """, (approval.run_id,))
    return f"Recording approved revision v{approval.revision} for task #{task_id}."


class RecordingQueue:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    async def next_recording(self) -> Recording | None:
        async with self.engine.connect() as conn:
            row = (await conn.exec_driver_sql("""
                SELECT s.task_id, s.revision, s.repo_url, s.branch, s.parent_sha, s.candidate_sha, s.rebuilt, s.attempt,
                       v.run_id, v.archive, a.sha256, a.approved_at
                FROM spec_recordings s JOIN tasks t ON t.id = s.task_id
                JOIN draft_approvals a ON a.task_id = s.task_id AND a.revision = s.revision
                JOIN draft_revisions v ON v.task_id = s.task_id AND v.revision = s.revision
                WHERE t.state = 'RECORDING_SPEC' AND s.commit_sha IS NULL
                  AND s.revision = (SELECT MAX(revision) FROM draft_approvals WHERE task_id = s.task_id)
                ORDER BY s.task_id LIMIT 1
            """)).first()
            return Recording(*row) if row else None

    async def active(self, job: Recording) -> bool:
        async with self.engine.connect() as conn:
            return bool((await conn.exec_driver_sql("""
                SELECT 1 FROM spec_recordings s JOIN tasks t ON t.id=s.task_id
                WHERE s.task_id=? AND s.revision=? AND s.attempt=? AND t.state='RECORDING_SPEC'
            """, (*job.key, job.attempt))).first())

    async def save_branch(self, job: Recording, branch: str) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("""
                UPDATE spec_recordings SET branch = ? WHERE task_id = ? AND revision = ?
            """, (branch, *job.key))

    async def save_candidate(self, job: Recording, parent_sha: str, candidate_sha: str, rebuilt: bool) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("""
                UPDATE spec_recordings SET parent_sha = ?, candidate_sha = ?, rebuilt = ?
                WHERE task_id = ? AND revision = ?
            """, (parent_sha, candidate_sha, rebuilt, *job.key))

    async def finish(
        self, job: Recording, *, commit: tuple[str, str] | None = None, error: str | None = None
    ) -> None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            current = (await conn.exec_driver_sql("""
                SELECT 1 FROM spec_recordings s JOIN tasks t ON t.id = s.task_id
                WHERE s.task_id = ? AND s.revision = ? AND s.attempt = ?
                  AND s.commit_sha IS NULL AND t.state = 'RECORDING_SPEC'
                  AND s.revision = (SELECT MAX(revision) FROM draft_approvals WHERE task_id = t.id)
            """, (*job.key, job.attempt))).first()
            if not current:
                return
            if commit is not None:
                sha, url = commit
                await conn.exec_driver_sql("""
                    UPDATE spec_recordings SET commit_sha = ?, commit_url = ? WHERE task_id = ? AND revision = ?
                """, (sha, url, *job.key))
                state, failure, kind = "IMPLEMENTING", None, "recording_success"
                reply = f"Task #{job.task_id} · IMPLEMENTING\nRevision v{job.revision} recorded.\n{sha[:7]}"
                markup = json.dumps(dict(inline_keyboard=[[dict(text="View specification commit", url=url)]]))
            else:
                state, kind = "FAILED", f"recording_failure:{job.attempt}"
                failure = json.dumps({"stage": "RECORDING_SPEC", "reason": error})
                reply = (f"Task #{job.task_id} failed during RECORDING_SPEC (v{job.revision}): {error}\n"
                         "Use /retry in this topic after correcting the cause.")
                markup = None
            await conn.exec_driver_sql(
                "UPDATE tasks SET state = ?, latest_failure = ? WHERE id = ?", (state, failure, job.task_id)
            )
            await conn.exec_driver_sql("""
                INSERT INTO draft_events(run_id, kind, reply, markup) VALUES (?, ?, ?, ?)
            """, (job.run_id, kind, reply, markup))
            if commit is not None and not await enqueue_implementation(conn, job.task_id):
                raise RuntimeError("Could not schedule the confirmed approval.")
