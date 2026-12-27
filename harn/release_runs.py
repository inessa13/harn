"""Task release journal and shared staging reservations."""

import json
from secrets import token_hex

from . import finalization_runs, rebase_runs, release_progress, release_targets, verification_runs
from .git_urls import Repository
from .interfaces import full_sha
from .revision_labels import label, short
from .release_versioning import BITBUCKET_POLICIES, tag_completion, tag_url


def service(url):
    repo = Repository.parse(url)
    return f"{repo.host}/{repo.path}/staging"


async def migrate(conn):
    for table, column in (("publication_events", "markup"), ("rollbacks", "service")):
        columns = await conn.exec_driver_sql(f"PRAGMA table_info({table})")
        if column not in {r.name for r in columns}:
            await conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS service_claims (
            service TEXT PRIMARY KEY, generation INTEGER NOT NULL DEFAULT 0, owner TEXT
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS release_previews (
            token TEXT PRIMARY KEY, task_id INTEGER NOT NULL, alias TEXT NOT NULL,
            chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
            service TEXT NOT NULL, generation INTEGER NOT NULL, snapshot TEXT NOT NULL,
            consumed INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS release_attempts (
            id INTEGER PRIMARY KEY, token TEXT UNIQUE NOT NULL REFERENCES release_previews(token),
            task_id INTEGER NOT NULL, alias TEXT NOT NULL, state TEXT NOT NULL, phase TEXT NOT NULL,
            merge_sha TEXT, candidate TEXT, run_id TEXT, run_url TEXT, deployment_id TEXT,
            reason TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    if "rollout" not in {r.name for r in await conn.exec_driver_sql("PRAGMA table_info(release_attempts)")}:
        await conn.exec_driver_sql("ALTER TABLE release_attempts ADD COLUMN rollout TEXT")
    columns = {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(release_previews)")}
    if "origin_update" not in columns:
        await conn.exec_driver_sql("ALTER TABLE release_previews ADD COLUMN origin_update INTEGER")
    await conn.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS latest_release ON release_attempts(task_id,alias,id)
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS release_events (
            id INTEGER PRIMARY KEY, event_key TEXT UNIQUE NOT NULL, task_id INTEGER NOT NULL,
            reply TEXT NOT NULL, markup TEXT, next_attempt_at INTEGER DEFAULT 0
        )
    """)
    if "message_id" not in {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(release_events)")}:
        await conn.exec_driver_sql("ALTER TABLE release_events ADD COLUMN message_id INTEGER")
    for r in await conn.exec_driver_sql("SELECT token,url FROM rollbacks WHERE service IS NULL"):
        await conn.exec_driver_sql("UPDATE rollbacks SET service=? WHERE token=?", (service(r.url), r.token))
    from . import ci_recovery
    await ci_recovery.migrate(conn)
    await rebase_runs.migrate(conn)
    await finalization_runs.migrate(conn)
    # Legacy aliases can share a repository. free() transfers ownership to the next active token.
    await conn.exec_driver_sql("""
        INSERT OR IGNORE INTO service_claims(service,owner)
        SELECT service,token FROM rollbacks WHERE state IN ('dispatching','unknown','running')
    """)


async def generation(conn, key):
    row = (await conn.exec_driver_sql("""
        SELECT generation,owner FROM service_claims WHERE service=?
    """, (key,))).first()
    if not row:
        return 0
    return None if row.owner else row.generation


async def reserve(conn, key, token, expected=None):
    """Caller holds BEGIN IMMEDIATE. Invalidate competing confirmations even after completion."""
    version = await generation(conn, key)
    if version is None or (expected is not None and version != expected):
        return False
    await conn.exec_driver_sql("""
        INSERT INTO service_claims VALUES (?,?,?)
        ON CONFLICT(service) DO UPDATE SET generation=excluded.generation, owner=excluded.owner
    """, (key, version + 1, token))
    # Keep ownership evidence for stale confirmation keyboards.
    await conn.exec_driver_sql("UPDATE release_previews SET consumed=1 WHERE service=? AND consumed=0", (key,))
    await conn.exec_driver_sql("""
        UPDATE rollbacks SET state='stale' WHERE service=? AND state='pending' AND token!=?
    """, (key, token))
    return True


async def free(conn, token):
    await conn.exec_driver_sql("""
        UPDATE service_claims SET owner=(SELECT token FROM rollbacks WHERE service=service_claims.service
            AND state IN ('dispatching','unknown','running') LIMIT 1) WHERE owner=?
    """, (token,))


async def published(conn, task_id):
    batch = (await conn.exec_driver_sql("""
        SELECT b.implementation_id,b.approval,t.projects,json_extract(d.result,'$.changes') AS evidence
        FROM publication_batches b JOIN tasks t ON t.id=b.task_id
        JOIN verification_requests q USING(implementation_id)
        LEFT JOIN draft_runs d ON d.run_id=b.implementation_id AND d.stage='IMPLEMENTING' AND json_valid(d.result)
        WHERE t.id=? AND t.state IN ('IMPLEMENTED','RELEASED','CLEANING_UP','DONE')
        AND b.state='done' AND q.state='passed' AND q.task_id=t.id
    """, (task_id,))).first()
    if not batch:
        return []
    checks = await verification_runs.progress(conn, batch.implementation_id)
    try:
        registered = json.loads(batch.projects)
    except (ValueError, TypeError):
        return []
    if not isinstance(registered, dict) or not batch.approval:
        return []
    if (set(registered) != {v.alias for v in checks}
            or any(v.state != "passed" or v.exit_code != 0 or v.failure_kind for v in checks)):
        return []
    changed = {v.alias: v.sha for v in checks if v.base != v.sha}
    rows = (await conn.exec_driver_sql("""
        SELECT p.*,p.rowid AS selection,COALESCE(a.state,'PENDING') AS state,
               a.candidate,a.merge_sha,a.run_url,a.rollout,a.reason,a.id AS attempt_id,t.chat_id,t.thread_id,
               json_extract(COALESCE(r.merge_snapshot,v.snapshot),'$.versioning') AS release_versioning
        FROM publications p JOIN tasks t ON t.id=p.task_id
        LEFT JOIN release_attempts a ON a.id=(SELECT MAX(id) FROM release_attempts
            WHERE task_id=p.task_id AND alias=p.alias)
        LEFT JOIN release_previews v ON v.token=a.token LEFT JOIN rebases r ON r.token=a.token
        WHERE p.task_id=? ORDER BY p.rowid
    """, (task_id,))).all()
    if len(rows) != len(changed):
        return []
    for p in rows:
        try:
            repo = Repository.parse(p.repository)
            if (repo != Repository.parse(registered[p.alias]) or p.provider != repo.host
                    or p.phase != "confirmed" or p.approval != batch.approval
                    or p.source != f"ai/task-{task_id}" or not full_sha(p.sha)
                    or p.sha != changed[p.alias] or p.remote_tip != p.sha or not p.pr_url
                    or type(p.pr_number) is not int or p.pr_number <= 0):
                return []
        except (KeyError, ValueError, TypeError):
            return []
    projects = []
    for row in rows:
        project = await rebase_runs.project(conn, row, batch.implementation_id)
        project.release_evidence = batch.evidence if isinstance(batch.evidence, str) else ""
        project.release_versioning = json.loads(row.release_versioning) if row.release_versioning else None
        if project.rebase and project.rebase.phase not in ("DONE", "FAILED", "CANCELLED"):
            project.release_versioning = json.loads(project.rebase.snapshot).get("versioning")
        project.busy = await generation(conn, service(row.repository)) is None
        projects.append(project)
    return projects


def progress(rows):
    return f"Release progress: {sum(p.state == 'RELEASED' for p in rows)}/{len(rows)}"


async def migrate_task_states(conn):
    for task_id in (await conn.exec_driver_sql("""
        SELECT t.id FROM tasks t JOIN publication_batches b ON t.id=b.task_id
        WHERE t.state='DONE' AND b.state='done' AND NOT EXISTS (
            SELECT 1 FROM artifact_jobs j WHERE j.task_id=t.id AND j.state='done')
        AND NOT EXISTS (SELECT 1 FROM task_topics tt WHERE tt.id=t.id AND tt.complete)
    """)).scalars():
        projects = await published(conn, task_id)
        if projects and all(project.state == "RELEASED" and not project.broken for project in projects):
            await finalization_runs.schedule(conn, task_id, projects)
            outcome, _ = await finalization_runs.describe(conn, task_id)
            if outcome == "complete":
                continue
            started = (await conn.exec_driver_sql("""
                SELECT EXISTS(SELECT 1 FROM finalization_steps WHERE task_id=? AND kind!='branch' AND attempts>0)
            """, (task_id,))).scalar_one()
            state = "CLEANING_UP" if started else "RELEASED"
        else:
            state = "IMPLEMENTED"
        await conn.exec_driver_sql("UPDATE tasks SET state=? WHERE id=?", (state, task_id))
        await conn.exec_driver_sql("""
            UPDATE publication_events SET reply=replace(reply,?,?), markup=?
            WHERE task_id=? AND next_attempt_at IS NOT NULL
        """, (f"Task #{task_id} · DONE\n", f"Task #{task_id} · IMPLEMENTED\n", markup(projects), task_id))
    await conn.exec_driver_sql("""
        UPDATE tasks SET state='CLEANING_UP' WHERE state IN ('IMPLEMENTED','DONE','FAILED') AND EXISTS (
            SELECT 1 FROM artifact_jobs j WHERE j.task_id=tasks.id AND j.state IN ('queued','running','failed','protected'))
    """)


def markup(rows, url=None, spec_url=None, artifact_links=(), *, behind=()):
    buttons = [[dict(text="View deployment", url=url)]] if url else []
    for p in rows:
        if p.broken:
            continue
        if p.rebase and p.rebase.phase not in ("FAILED", "CANCELLED", "DONE"):
            if p.rebase.phase == "WAITING":
                label = "CI fix" if json.loads(p.rebase.snapshot)["action"] == "ci_fix" else "rebase"
                buttons.append([dict(text=f"Cancel {label} {p.alias}", callback_data=f"rel:k:{p.rebase.token}")])
            continue
        if not p.busy and p.state in ("PENDING", "FAILED"):
            label = "Retry deployment" if p.candidate else "Release"
            if p.candidate and getattr(p, "rollout", None):
                label = f"Retry {release_targets.pending(json.loads(p.rollout))}"
            if p.candidate and tag_completion(getattr(p, "release_versioning", None)):
                label = "Retry tag verification"
            actions = [] if p.candidate or p.merge_sha or p.selection not in behind else [
                dict(text=f"🔄 Rebase {p.alias}", callback_data=f"rel:b:{p.selection}")]
            buttons.append(actions + [dict(text=f"🚀 {label} {p.alias}", callback_data=f"rel:s:{p.selection}")])
    if spec_url:
        buttons.append([dict(text="View specification commit", url=spec_url)])
    buttons.extend([dict(text=text, url=link)] for text, link in artifact_links)
    return json.dumps(dict(inline_keyboard=buttons)) if buttons else None


async def preview(store, message, project, version, snapshot):
    async with store.engine.begin() as conn:
        return await save_preview(conn, message, project, version, snapshot)


async def save_preview(conn, message, project, version, snapshot, *, origin_update=None, automation_id=None):
    token = token_hex(16)
    await conn.exec_driver_sql("""
        INSERT INTO release_previews(token,task_id,alias,chat_id,thread_id,user_id,service,generation,snapshot,origin_update,automation_id)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
    """, (token, project.task_id, project.alias, message.chat_id, message.thread_id, message.user_id,
          service(project.repository), version, json.dumps(snapshot), origin_update, automation_id))
    return token


async def consume(store, message, token, confirm):
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        return await consume_locked(conn, message, token, confirm)


async def consume_locked(conn, message, token, confirm, *, release_conflicts=False):
    row = (await conn.exec_driver_sql("""
        UPDATE release_previews SET consumed=1 WHERE token=? AND chat_id=? AND thread_id=? AND user_id=?
            AND consumed=0 RETURNING *
    """, (token, message.chat_id, message.thread_id, message.user_id))).first()
    if not confirm or not row:
        return row
    if await discard_accepted(conn, row.task_id):
        return None
    if (await conn.exec_driver_sql("SELECT state FROM tasks WHERE id=?", (row.task_id,))).scalar_one() != "IMPLEMENTED":
        return None
    projects = await published(conn, row.task_id)
    project = next((p for p in projects if p.alias == row.alias), None)
    data = json.loads(row.snapshot)
    if (not project or project.broken or data.get("head", project.sha) != project.sha
            or ("previous_pr" in data and not rebase_runs.matches_pull(project, data))
            or project.state not in ("PENDING", "FAILED")
            or (project.chat_id, project.thread_id) != (row.chat_id, row.thread_id)
            or service(project.repository) != row.service
            or not await reserve(conn, row.service, token, row.generation)):
        return None
    await conn.exec_driver_sql("DELETE FROM artifact_prompts WHERE task_id=?", (row.task_id,))
    if data["action"] in ("rebase", "update", "ci_fix", "ci_retry"):
        await rebase_runs.begin(conn, row, project, data, release_conflicts=release_conflicts)
        await release_progress.refresh(conn, token)
        return row
    state = "MERGING" if data["action"] == "merge" else "MERGED"
    phase = "CONFIRMED" if state == "MERGING" else state
    await conn.exec_driver_sql("""
        INSERT INTO release_attempts(token,task_id,alias,state,phase,merge_sha,candidate)
        VALUES (?,?,?,?,?,?,?)
    """, (token, row.task_id, row.alias, state, phase, data["merge"], data["candidate"]))
    await release_progress.refresh(conn, token)
    return row


async def discard_accepted(conn, task_id):
    return (await conn.exec_driver_sql("""
        SELECT 1 FROM artifact_jobs WHERE task_id=? AND state!='protected'
          AND NOT EXISTS (SELECT 1 FROM release_attempts WHERE task_id=? AND merge_sha IS NOT NULL)
    """, (task_id, task_id))).first()


async def pending(store, message, token):
    async with store.engine.connect() as conn:
        return (await conn.exec_driver_sql("""
            SELECT * FROM release_previews WHERE token=? AND chat_id=? AND thread_id=? AND user_id=? AND consumed=0
        """, (token, message.chat_id, message.thread_id, message.user_id))).first()


async def active(store, chat_id, token=None):
    async with store.engine.connect() as conn:
        return (await conn.exec_driver_sql("""
            SELECT a.*,COALESCE(r.merge_snapshot,p.snapshot) AS snapshot,p.chat_id,p.thread_id,p.user_id,p.automation_id,
                   unixepoch()-unixepoch(a.created_at) AS age,
                   unixepoch()-unixepoch(a.updated_at) AS phase_age FROM release_attempts a
            JOIN release_previews p USING(token) LEFT JOIN rebases r USING(token)
            WHERE p.chat_id=? AND a.state NOT IN ('FAILED','RELEASED') AND (? IS NULL OR a.token=?)
        """, (chat_id, token, token))).all()


async def waiting_for_tag(store, row, tag):
    reason = f"PR merged at {row.merge_sha}. Waiting for release tag {tag} on that merge."
    plan = json.loads(row.snapshot).get("versioning")
    if tag_completion(plan):
        reason += f" Version: {plan['version']}."
    else:
        reason += " Deployment has not started."
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("""
            UPDATE release_attempts SET reason=? WHERE id=? AND state='MERGED' AND merge_sha=? AND reason IS NULL
        """, (reason, row.id, row.merge_sha))


async def advance(store, attempt, state, *, reason=None, merge=None, candidate=None, run=None, deployment=None,
                  settings=None, revision=None, failure=None):
    """Compare the saved checkpoint before advancing it or granting the dispatch right."""
    rollout, more = release_targets.checkpoint(attempt, state, reason, run, deployment)
    phase = attempt.phase if state == "UNKNOWN" else state
    if more:
        # The next poll rechecks authorization, merge, tag and the next target before dispatch.
        state, phase = "DEPLOYING", "MERGED"
    event = run or state in ("RELEASED", "FAILED", "UNKNOWN")
    if event and revision is None and settings is not None:
        info = json.loads(attempt.snapshot)
        revision = await label(settings, info["repository"], candidate or attempt.candidate or info["head"])
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        row = (await conn.exec_driver_sql("""
            UPDATE release_attempts SET state=?,phase=?,reason=?,updated_at=CURRENT_TIMESTAMP,
                merge_sha=COALESCE(?,merge_sha),candidate=COALESCE(?,candidate),
                rollout=?,run_id=CASE WHEN ? THEN NULL ELSE COALESCE(?,run_id) END,
                run_url=CASE WHEN ? THEN NULL ELSE COALESCE(?,run_url) END,
                deployment_id=CASE WHEN ? THEN NULL ELSE COALESCE(?,deployment_id) END
            WHERE id=? AND state=? AND phase=? AND run_id IS ? AND merge_sha IS ? AND rollout IS ? RETURNING *
        """, (state, phase, reason, merge, candidate, rollout, more, run.id if run else None,
              more, run.url if run else None, more, deployment, attempt.id,
              attempt.state, attempt.phase, attempt.run_id, attempt.merge_sha, attempt.rollout))).first()
        if not row:
            return None
        if state != attempt.state or run or row.phase != attempt.phase:
            await release_progress.refresh(conn, row.token)
        if state in ("RELEASED", "FAILED"):
            await free(conn, row.token)
        if event:
            services = await published(conn, row.task_id)
            if state == "RELEASED":
                await finalization_runs.schedule(conn, row.task_id, services)
            origin = (await conn.exec_driver_sql("""
                SELECT COALESCE(r.merge_snapshot,p.snapshot) AS snapshot,p.automation_id FROM release_previews p
                LEFT JOIN rebases r USING(token) WHERE p.token=?
            """, (row.token,))).one()
            info = json.loads(origin.snapshot)
            title = {"RELEASED": "✅ Released", "FAILED": "❌ Release failed", "UNKNOWN": "⚠️ Outcome unknown · Release",
                     "DEPLOYING": "🚀 Deployment started"}[state]
            if origin.automation_id:
                title += " automatically" if state == "RELEASED" else " · Automatic release"
            plan = info.get("versioning")
            tagged = tag_completion(plan)
            links = []
            if tagged or (plan or {}).get("policy") in BITBUCKET_POLICIES:
                text = (f"{title} · {row.alias}\n\nVersion: {plan['version']}\n"
                        f"{'Tag' if state == 'RELEASED' else 'Expected tag'}: {plan['tag']}\n"
                        f"Commit: {short(row.merge_sha or info['head'])}")
                if rollout:
                    text += "\n" + release_targets.progress(json.loads(rollout))
                elif not tagged:
                    text += "\nEnvironment: staging"
                if original := info.get("original_pr"):
                    links.extend([("Original PR", original["url"]), ("Release PR", info["url"])])
                else:
                    links.append(("Pull request", info["url"]))
                if state == "RELEASED":
                    links.append(("View tag", tag_url(info["repository"], plan["tag"])))
            else:
                text = (f"{title} · Task #{row.task_id}\nService: {row.alias}\nEnvironment: staging\n"
                        f"Commit: {revision or short(row.candidate or info['head'])}\nPull request: {info['url']}")
            if state in ("UNKNOWN", "FAILED"):
                stage = {"CONFIRMED": "Checking merge eligibility", "MERGING": "Merging the PR",
                         "MERGED": "Checking release tag and staging" if (info.get("versioning") or {}).get("tag")
                         else "Checking staging", "DEPLOYING": "Deploying to staging"}[attempt.phase]
                if rollout and attempt.phase in ("DEPLOYING", "MERGED"):
                    stage = "Checking release and deploying " + release_targets.pending(json.loads(rollout))
                if tagged and attempt.phase == "MERGED":
                    stage = "Checking release tag"
                text += f"\nPR #{info['number']} · Stage: {stage}"
                update = (await conn.exec_driver_sql("""
                    SELECT p.snapshot FROM rebases r JOIN release_previews p USING(token)
                    WHERE r.token=? AND r.confirmed=1
                """, (row.token,))).first()
                if update:
                    initial = json.loads(update.snapshot)
                    effect = ("Accepted verified commit" if initial.get("current") and
                              info["head"] == initial.get("external_head", initial["head"]) else "Branch updated to")
                    text += f"\n{effect} {info['head']}."
                if attempt.phase in ("CONFIRMED", "MERGING"):
                    text += ("\nMerge outcome uncertain." if state == "UNKNOWN" else "\nNo merge completed.")
                    if not tagged:
                        text += " Deployment did not start."
                else:
                    text += f"\nPR merged at {row.merge_sha}."
                    if tagged:
                        text += " Check the expected tag in /details."
                    elif state == "UNKNOWN":
                        text += " Deployment outcome uncertain."
                    elif not row.run_id:
                        text += " No deployment started."
                    else:
                        text += " Check the deployment run before retrying."
            if reason:
                text += "\n" + reason
            if services:
                text += "\n\n" + progress(services)
            keyboard = markup(services, row.run_url, artifact_links=links)
            if failure:
                from . import ci_recovery
                project = next(p for p in services if p.alias == row.alias)
                buttons = await ci_recovery.offer(conn, project, failure)
                if buttons:
                    text = ci_recovery.summary(project, failure)
                    keyboard = json.dumps(dict(inline_keyboard=buttons))
            await conn.exec_driver_sql("""
                INSERT OR IGNORE INTO release_events(event_key,task_id,reply,markup,next_attempt_at) VALUES (?,?,?,?,?)
            """, (f"{row.id}:{state}:{row.phase}", row.task_id, text, keyboard,
                  0 if state in ("UNKNOWN", "FAILED") else None))
            if state == "RELEASED" and services and all(p.state == "RELEASED" and not p.broken for p in services):
                await conn.exec_driver_sql("UPDATE tasks SET state='RELEASED' WHERE id=? AND state='IMPLEMENTED'",
                                           (row.task_id,))
                await finalization_runs.announce(conn, row.task_id)
        return row
