"""Bind one publication to one verified implementation and journal its writes."""

import json
from collections.abc import Callable
from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import release_progress, release_runs, verification_runs
from .git_urls import Repository
from .interfaces import GitProvider, full_sha
from .publication import Batch, Project, PublicationError


async def migrate(conn: AsyncConnection) -> None:
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS publication_batches (
            task_id INTEGER PRIMARY KEY REFERENCES tasks(id),
            implementation_id TEXT UNIQUE REFERENCES verification_requests(implementation_id),
            approval TEXT, state TEXT NOT NULL, token TEXT, attempt INTEGER NOT NULL DEFAULT 1
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS publications (
            task_id INTEGER NOT NULL REFERENCES publication_batches(task_id), alias TEXT NOT NULL,
            provider TEXT NOT NULL, repository TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL,
            sha TEXT NOT NULL, approval TEXT NOT NULL, phase TEXT NOT NULL DEFAULT 'pending',
            remote_tip TEXT, create_attempt INTEGER, pr_number INTEGER, pr_url TEXT, error TEXT,
            PRIMARY KEY(task_id, alias)
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS publication_events (
            id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES publication_batches(task_id),
            attempt INTEGER NOT NULL, reply TEXT NOT NULL, next_attempt_at INTEGER DEFAULT 0,
            message_id INTEGER, UNIQUE(task_id, attempt)
        )
    """)


async def verified(conn: AsyncConnection, task_id: int, provider_for: Callable[[Repository], GitProvider]):
    """Use the last attempt for each verified SHA, in the original registration order."""
    request = (await conn.exec_driver_sql("""
        SELECT * FROM verification_requests WHERE task_id = ? AND state = 'passed'
    """, (task_id,))).first()
    if not request:
        raise PublicationError(None, "verification", "Missing passing verification request.")
    rows = await verification_runs.progress(conn, request.implementation_id)
    try:
        run = await verification_runs.validate_inputs(conn, request, rows)
    except verification_runs.InvalidInputs as exc:
        alias = str(exc) if str(exc) not in ("project set", "recorded approval") else None
        raise PublicationError(alias, "verification", f"Missing or inconsistent evidence for {exc}.") from None
    aliases = {r.alias for r in await conn.exec_driver_sql(
        "SELECT DISTINCT alias FROM verification_runs WHERE implementation_id=?", (run.run_id,))}
    if aliases != {row.alias for row in rows}:
        raise PublicationError(None, "verification", "Unexpected verification attempt set.")
    approval = (await conn.exec_driver_sql("""
        SELECT s.repo_url, s.commit_url, v.archive FROM spec_recordings s
        JOIN draft_revisions v USING(task_id,revision) WHERE s.task_id = ? AND s.revision = ?
    """, (task_id, run.revision))).one()
    if (sha256(approval.archive).hexdigest() != run.sha256 or not full_sha(run.spec_commit)
            or provider_for(Repository.parse(approval.repo_url)).commit_url(run.spec_commit) != approval.commit_url):
        raise PublicationError(None, "approval", "Inconsistent recorded specification.")
    bases = {b.alias: b for b in await conn.exec_driver_sql(
        "SELECT alias,url,branch FROM project_bases WHERE task_id = ?", (task_id,))}
    projects = []
    registered = json.loads(run.projects)
    if not isinstance(registered, dict):
        raise PublicationError(None, "verification", "Invalid saved registration.")
    for row in rows:
        base = bases[row.alias]
        if (row.state != "passed" or row.exit_code != 0 or row.failure_kind or not full_sha(row.sha)
                or not full_sha(row.base) or not base.branch.strip() or registered[row.alias] != base.url
                or base.branch == f"ai/task-{task_id}"):
            raise PublicationError(row.alias, "verification", "Invalid project, target or verification result.")
        repo = Repository.parse(base.url)
        if any(p.repository == repo for p in projects):
            raise PublicationError(row.alias, "verification", "Duplicate repository identity.")
        projects.append(Project(row.alias, repo, base.branch, row.base, row.sha))
    if not any(p.sha != p.base for p in projects):
        raise PublicationError(None, "verification", "No changed verified commits.")
    return run.run_id, approval.commit_url, projects


async def bind(conn, claim, provider_for) -> Batch:
    task_id = claim.task_id
    try:
        implementation, link, projects = await verified(conn, task_id, provider_for)
    except (ValueError, TypeError, KeyError, RecursionError):
        raise PublicationError(None, "verification", "Invalid saved repository or evidence.") from None
    first = claim.implementation_id is None
    if first:
        await conn.exec_driver_sql("""
            UPDATE publication_batches SET implementation_id=?, approval=? WHERE task_id=?
        """, (implementation, link, task_id))
    elif (implementation, link) != (claim.implementation_id, claim.approval):
        raise PublicationError(None, "verification", "The saved implementation or approval changed.")
    saved = {r.alias: r for r in await conn.exec_driver_sql("SELECT * FROM publications WHERE task_id=?", (task_id,))}
    for index, p in enumerate(projects):
        if p.base == p.sha:
            continue
        key = (p.repository.host, p.repository.url, f"ai/task-{task_id}", p.target, p.sha, link)
        if first:
            await conn.exec_driver_sql("""
                INSERT INTO publications(task_id,alias,provider,repository,source,target,sha,approval)
                VALUES (?,?,?,?,?,?,?,?)
            """, (task_id, p.alias, *key))
        else:
            row = saved.pop(p.alias, None)
            if not row or (row.provider, row.repository, row.source, row.target, row.sha, row.approval) != key:
                raise PublicationError(p.alias, "verification", "Publication inputs changed.")
            projects[index] = replace(p, create_attempt=row.create_attempt, number=row.pr_number, url=row.pr_url)
    if saved:
        raise PublicationError(None, "verification", "Unexpected publication entries.")
    return Batch(task_id, claim.token, claim.attempt, link, tuple(projects))


async def details(conn, task_id):
    rows = await conn.exec_driver_sql("""
        SELECT b.alias,b.branch,p.phase,p.pr_url,v.sha,b.sha AS base
        FROM project_bases b JOIN verification_requests q USING(task_id)
        JOIN verification_projects v ON v.implementation_id=q.implementation_id AND v.alias=b.alias
        LEFT JOIN publications p ON p.task_id=b.task_id AND p.alias=b.alias
        WHERE b.task_id=? AND q.state='passed' ORDER BY v.position
    """, (task_id,))
    lines = []
    for row in rows:
        phase = row.phase or ("unchanged" if row.sha == row.base else "pending")
        link = f" · {row.pr_url}" if row.pr_url else ""
        lines.append(f"{row.alias} → {row.branch}: {phase}{link}")
    return "\n".join(["Publication", *lines]) if lines else None


async def outcome(conn, task_id, attempt, error=None, verification_summary=None):
    rows = (await conn.exec_driver_sql(
        "SELECT alias,phase,pr_url FROM publications WHERE task_id=? ORDER BY rowid", (task_id,))).all()
    if error:
        reason = f"{error.operation}: {error} Use /retry in this topic to resume publication."
        failure = json.dumps({"stage": "PUBLISHING", "project": error.alias, "reason": reason})
        state = "FAILED"
        summary = f"PUBLISHING · {error.alias or 'task'} · {reason}"
        await conn.exec_driver_sql("UPDATE publications SET error=? WHERE task_id=? AND alias=?",
                                   (reason, task_id, error.alias))
    else:
        if not rows or any(r.phase != "confirmed" or not r.pr_url for r in rows):
            raise RuntimeError("Cannot complete an unconfirmed publication.")
        state, failure = "IMPLEMENTED", None
        run_id = (await conn.exec_driver_sql(
            "SELECT implementation_id FROM publication_batches WHERE task_id=?", (task_id,))).scalar_one()
        summary = verification_summary or await verification_runs.details(conn, run_id)
    links = "".join(f"\n{r.alias}: {r.pr_url}" for r in rows if r.pr_url)
    await conn.exec_driver_sql("UPDATE tasks SET state=?,latest_failure=? WHERE id=?", (state, failure, task_id))
    await conn.exec_driver_sql("UPDATE publication_batches SET state=?,token=NULL WHERE task_id=?",
                               ("failed" if error else "done", task_id))
    services = await release_runs.published(conn, task_id)
    if services:
        links += "\n\n" + release_runs.progress(services)
        await release_progress.schedule(conn, task_id, published=True)
    await conn.exec_driver_sql("INSERT INTO publication_events(task_id,attempt,reply,markup) VALUES (?,?,?,?)",
                               (task_id, attempt, f"Task #{task_id} · {state}\n{summary}{links}",
                                release_runs.markup(services)))


async def retry(conn, task_id):
    changed = await conn.exec_driver_sql("""
        UPDATE publication_batches SET state='queued',attempt=attempt+1 WHERE task_id=? AND state='failed'
    """, (task_id,))
    if not changed.rowcount:
        return f"Task #{task_id} has no failed publication to resume."
    await conn.exec_driver_sql("UPDATE tasks SET state='PUBLISHING',latest_failure=NULL WHERE id=?", (task_id,))
    await conn.exec_driver_sql("UPDATE publications SET error=NULL WHERE task_id=?", (task_id,))
    return f"Task #{task_id} · PUBLISHING · Resuming publication."


class PublicationQueue:
    def __init__(self, engine: AsyncEngine, provider_for: Callable[[Repository], GitProvider], settings=None):
        self.engine = engine
        self.provider_for = provider_for
        self.settings = settings

    async def recover(self):
        """Only the process holding the publisher lock may reclaim interrupted batches."""
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("""
                UPDATE publication_batches SET state='cancelled',token=NULL WHERE state='active'
                AND task_id IN (SELECT id FROM tasks WHERE state='DECLINED')
            """)
            await conn.exec_driver_sql("""
                UPDATE publication_batches SET state='queued',token=NULL WHERE state='active'
                AND task_id IN (SELECT id FROM tasks WHERE state='PUBLISHING')
            """)

    async def claim(self) -> Batch | None:
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            task_id = (await conn.exec_driver_sql("""
                SELECT t.id FROM tasks t LEFT JOIN publication_batches b ON t.id=b.task_id
                WHERE t.state='PUBLISHING' AND (b.state IS NULL OR b.state='queued')
                ORDER BY t.id LIMIT 1
            """)).scalar_one_or_none()
            if task_id is None:
                return None
            claim = (await conn.exec_driver_sql("""
                INSERT INTO publication_batches(task_id,state,token) VALUES (?,'active',?)
                ON CONFLICT(task_id) DO UPDATE SET state='active',token=excluded.token
                WHERE state='queued' RETURNING *
            """, (task_id, uuid4().hex))).one()
            try:
                return await bind(conn, claim, self.provider_for)
            except PublicationError as exc:
                await outcome(conn, task_id, claim.attempt, exc)
            return None

    async def record(self, batch, project, tip, *, phase=None, pr=None):
        async with self.engine.begin() as conn:
            result = await conn.exec_driver_sql("""
                UPDATE publications SET remote_tip=?, phase=COALESCE(?,phase),
                    create_attempt=CASE WHEN ?='creating' THEN ? ELSE create_attempt END,
                    pr_number=COALESCE(?,pr_number), pr_url=COALESCE(?,pr_url)
                WHERE task_id=? AND alias=? AND sha=? AND EXISTS (
                    SELECT 1 FROM publication_batches b JOIN tasks t ON t.id=b.task_id
                    WHERE b.task_id=? AND b.token=? AND b.state='active' AND
                        (t.state='PUBLISHING' OR (t.state='DECLINED' AND COALESCE(?,'') NOT IN ('pushing','creating'))))
            """, (tip, phase, phase, batch.attempt, pr.number if pr else None, pr.url if pr else None,
                  batch.task_id, project.alias, project.sha, batch.task_id, batch.token, phase))
            if not result.rowcount:
                raise PublicationError(project.alias, "journal", "Stale publication claim.")

    async def finish(self, batch, error=None):
        summary = None
        if not error and self.settings is not None:
            async with self.engine.connect() as conn:
                context = (await conn.exec_driver_sql("""
                    SELECT b.implementation_id,t.projects FROM publication_batches b JOIN tasks t ON t.id=b.task_id
                    WHERE b.task_id=? AND b.token=? AND b.state='active' AND t.state='PUBLISHING'
                """, (batch.task_id, batch.token))).first()
                if context:
                    summary = await verification_runs.details(conn, context.implementation_id,
                                                              self.settings, json.loads(context.projects))
        async with self.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            await conn.exec_driver_sql("""
                UPDATE publication_batches SET state='cancelled',token=NULL WHERE task_id=? AND token=?
                AND task_id IN (SELECT id FROM tasks WHERE state='DECLINED')
            """, (batch.task_id, batch.token))
            current = (await conn.exec_driver_sql("""
                SELECT b.* FROM publication_batches b JOIN tasks t ON t.id=b.task_id
                WHERE b.task_id=? AND b.token=? AND b.state='active' AND t.state='PUBLISHING'
            """, (batch.task_id, batch.token))).first()
            if not current:
                return
            if not error:
                try:
                    await bind(conn, current, self.provider_for)
                except PublicationError as exc:
                    error = exc
            await outcome(conn, batch.task_id, current.attempt, error, summary)
