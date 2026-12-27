"""Durable checkpoints for release cleanup, separate from deployment results."""

import json
from hashlib import sha256
from time import time

from . import release_progress, spec_repair_runs, task_topics
from .release_versioning import tag_url


async def migrate(conn):
    await spec_repair_runs.migrate(conn)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS finalization_steps (
            task_id INTEGER NOT NULL REFERENCES tasks(id), step TEXT NOT NULL,
            kind TEXT NOT NULL, binding TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
            attempts INTEGER NOT NULL DEFAULT 0, next_at INTEGER NOT NULL DEFAULT 0,
            parent_sha TEXT, candidate_sha TEXT, detail TEXT,
            PRIMARY KEY(task_id,step)
        )
    """)
    await conn.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS pending_finalization ON finalization_steps(next_at,task_id,step)
        WHERE state='queued'
    """)


    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS cleanup_announcements (
            task_id INTEGER PRIMARY KEY REFERENCES tasks(id), message_id INTEGER, delete_token TEXT NOT NULL,
            generation INTEGER NOT NULL DEFAULT 1, next_attempt_at INTEGER DEFAULT 0
        )
    """)


async def recover_announcements(conn):
    await conn.exec_driver_sql("""
        INSERT OR IGNORE INTO cleanup_announcements(task_id,delete_token)
        SELECT t.id,lower(hex(randomblob(16))) FROM tasks t
        WHERE EXISTS (SELECT 1 FROM finalization_steps WHERE task_id=t.id AND step='workspace')
        AND (t.state IN ('RELEASED','CLEANING_UP') OR EXISTS (
            SELECT 1 FROM release_events WHERE task_id=t.id AND event_key='full:'||t.id
            AND next_attempt_at IS NOT NULL))
    """)
    await conn.exec_driver_sql("""
        UPDATE release_events SET next_attempt_at=NULL WHERE next_attempt_at IS NOT NULL
        AND (event_key='full:'||task_id OR (event_key LIKE 'finalization:%' AND (
            reply NOT LIKE '%Release cleanup: blocked.%' OR EXISTS (
                SELECT 1 FROM finalization_steps WHERE task_id=release_events.task_id AND step='workspace'))))
    """)


async def announce(conn, task_id):
    await conn.exec_driver_sql("""
        INSERT INTO cleanup_announcements(task_id,delete_token)
        SELECT ?,lower(hex(randomblob(16))) WHERE EXISTS (
            SELECT 1 FROM finalization_steps WHERE task_id=? AND step='workspace')
        ON CONFLICT(task_id) DO UPDATE SET generation=generation+1,
            next_attempt_at=COALESCE(next_attempt_at,0)
    """, (task_id, task_id))
    await conn.exec_driver_sql("""
        UPDATE release_events SET next_attempt_at=NULL WHERE task_id=? AND event_key LIKE 'early-cleanup-blocker:%'
            AND EXISTS (SELECT 1 FROM cleanup_announcements WHERE task_id=?)
    """, (task_id, task_id))


async def announcement(conn, task_id):
    record = (await conn.exec_driver_sql("SELECT * FROM cleanup_announcements WHERE task_id=?", (task_id,))).one()
    outcome, report = await describe(conn, task_id)
    links = []
    results = []
    for project in await conn.exec_driver_sql("""
        SELECT a.alias,a.run_url,a.rollout,a.candidate,a.merge_sha,json_extract(s.binding,'$.pr_url') AS pr_url,
               json_extract(s.binding,'$.repository') AS repository,
               json_extract(s.binding,'$.original_url') AS original_url,
               json_extract(COALESCE(r.merge_snapshot,p.snapshot),'$.versioning') AS plan
        FROM finalization_steps s JOIN release_attempts a ON a.id=json_extract(s.binding,'$.attempt_id')
        JOIN release_previews p ON p.token=a.token LEFT JOIN rebases r ON r.token=a.token
        WHERE s.task_id=? AND s.kind='branch' AND s.step='branch:'||a.alias ORDER BY a.alias
    """, (task_id,)):
        buttons = [{"text": f"{project.alias} · {label}", "url": url}
                   for label, url in (("Pull request", project.pr_url), ("View deployment", project.run_url)) if url]
        if project.rollout:
            buttons = buttons[:1] + [{"text": name, "url": item["run_url"]}
                                     for name, item in json.loads(project.rollout).items()]
        if project.original_url:
            buttons[0]["text"] = f"{project.alias} · Release PR"
            buttons.insert(0, {"text": f"{project.alias} · Original PR", "url": project.original_url})
        plan = json.loads(project.plan) if project.plan else None
        version = f" · v{plan['version']}" if plan and plan.get("version") else ""
        commit = project.candidate or project.merge_sha
        results.append(f"📦 {project.alias}{version}\nCommit: {commit[:7]}")
        if plan and plan.get("tag"):
            buttons.append({"text": f"{project.alias} · View tag", "url": tag_url(project.repository, plan["tag"])})
        if buttons:
            links.append(buttons)
    detail = (await conn.exec_driver_sql("""
        SELECT detail FROM finalization_steps WHERE task_id=? AND step='spec' AND state='done'
    """, (task_id,))).scalar_one_or_none() or ""
    prefix, _, archive_url = detail.partition(": ")
    if prefix.endswith("specs synced and change archived") or prefix == "Specs synced and change archived":
        if archive_url.startswith("https://") and len(archive_url.split()) == 1:
            links.append([{"text": "View archived change", "url": archive_url}])
    markup = json.dumps({"inline_keyboard": links}) if links else None
    _, controls = await spec_repair_runs.describe(conn, task_id, markup)
    heading = f"✅ Task #{task_id} · " + ("DONE" if outcome == "complete" else "RELEASED")
    if not results and outcome != "complete":
        heading += " to staging."
    progress = await release_progress.load(conn, task_id)
    if progress:
        results.append("Release duration: " + release_progress.duration(progress.elapsed))
    if outcome == "complete" and results:
        steps = ["✅ Release confirmed"]
        for row in await conn.exec_driver_sql("""
            SELECT step,detail FROM finalization_steps WHERE task_id=? ORDER BY step
        """, (task_id,)):
            if row.step.startswith("branch:"):
                action = "already absent" if "already absent" in (row.detail or "") else "removed"
                steps.append(f"✅ Task branch {action} · {row.step[7:]}")
            elif row.step == "spec":
                steps.append("✅ Specifications archived")
            elif row.step == "workspace":
                steps.append("✅ Workspace removed")
        report = "\n".join(steps)
    text = "\n\n".join([heading, *results, report or "Release cleanup: pending."])
    if len(text.encode("utf-16-le")) > 8000:
        text = (f"{heading}\nRelease cleanup: {outcome}.\n"
                "See /details for individual steps and recovery actions.")
    text, markup = await task_topics.offer(conn, task_id, text, controls or markup, token=record.delete_token)
    return record.generation, text, markup


async def protects_change(conn, task_id):
    return (await conn.exec_driver_sql("""
        SELECT EXISTS (SELECT 1 FROM release_attempts WHERE task_id=? AND
            (state!='FAILED' OR merge_sha IS NOT NULL OR deployment_id IS NOT NULL))
        OR EXISTS (SELECT 1 FROM rebases r JOIN service_claims c ON c.owner=r.token WHERE r.task_id=?)
        OR EXISTS (SELECT 1 FROM finalization_steps WHERE task_id=?)
    """, (task_id, task_id, task_id))).scalar_one()


async def schedule(conn, task_id, projects):
    released = [project for project in projects if project.state == "RELEASED"]
    for project in released:
        evidence = (await conn.exec_driver_sql("""
            SELECT COALESCE(r.merge_snapshot,p.snapshot) AS snapshot FROM release_attempts a
            JOIN release_previews p USING(token) LEFT JOIN rebases r USING(token) WHERE a.id=?
        """, (project.attempt_id,))).one()
        snapshot = json.loads(evidence.snapshot)
        binding = {
            "alias": project.alias, "repository": project.repository, "source": project.source,
            "target": snapshot.get("target"), "publication_target": project.target,
            "pr_number": project.pr_number, "pr_url": project.pr_url,
            "sha": project.sha, "merge_sha": project.merge_sha, "attempt_id": project.attempt_id,
            "broken": project.broken or snapshot.get("head") != project.sha,
        }
        original = snapshot.get("original_pr")
        if original:
            binding["broken"] |= original != project.original_pr
            await enqueue(conn, task_id, "branch:original:" + project.alias, "branch", dict(
                binding, source=original["source"], sha=original["head"], merge_sha=original["merge"],
                pr_number=original["number"], pr_url=original["url"]))
            binding["original_url"] = original["url"]
        await enqueue(conn, task_id, "branch:" + project.alias, "branch", binding)
    if released and len(released) == len(projects) and not any(project.broken for project in released):
        stamp = (await conn.exec_driver_sql("""
            SELECT MAX(unixepoch(updated_at)) FROM release_attempts WHERE task_id=? AND state='RELEASED'
        """, (task_id,))).scalar_one()
        await enqueue(conn, task_id, "spec", "spec", {
            "implementation": released[0].implementation, "approval": released[0].approval, "stamp": stamp,
        })
        await enqueue(conn, task_id, "workspace", "workspace", {})


async def enqueue(conn, task_id, step, kind, binding):
    await conn.exec_driver_sql("""
        INSERT OR IGNORE INTO finalization_steps(task_id,step,kind,binding) VALUES(?,?,?,?)
    """, (task_id, step, kind, json.dumps(binding)))


async def retry(conn, task_id):
    await conn.exec_driver_sql("UPDATE spec_repairs SET state='expired' WHERE task_id=? AND state='offered'", (task_id,))
    await conn.exec_driver_sql("""
        UPDATE finalization_steps SET state='queued',attempts=0,next_at=0,detail=NULL
        WHERE task_id=? AND state='blocked'
        AND (step!='spec' OR NOT EXISTS (SELECT 1 FROM spec_repairs r WHERE r.task_id=finalization_steps.task_id
            AND r.state IN ('preparing','running','waiting','ready','publishing')))
    """, (task_id,))
    repair = await spec_repair_runs.latest(conn, task_id)
    await announce(conn, task_id)
    if repair and repair.state in spec_repair_runs.ACTIVE:
        return f"Task #{task_id} spec repair is active. See /details for progress; no competing spec retry was started."
    state, _ = await describe(conn, task_id)
    return f"Task #{task_id} release cleanup: {state}. See /details for individual steps."


async def describe(conn, task_id):
    rows = (await conn.exec_driver_sql("""
        SELECT step,state,detail FROM finalization_steps WHERE task_id=? ORDER BY step
    """, (task_id,))).all()
    if not rows:
        return None, None
    states = {row.state for row in rows}
    status = ("blocked" if "blocked" in states else "pending" if states != {"done"} else
              "complete" if any(row.step == "workspace" for row in rows) else "waiting for full release")
    lines = [f"Release cleanup: {status}."]
    for row in rows:
        label = (f"Product branch ({row.step.removeprefix('branch:')})" if row.step.startswith("branch:")
                 else "Meta-repository" if row.step == "spec" else "Workspace")
        lines.append(f"{label}: {row.detail or ('complete' if row.state == 'done' else 'pending')}")
    repair, controls = await spec_repair_runs.describe(conn, task_id)
    if repair:
        lines.append(f"Spec repair: {repair}")
    if status == "blocked" and not controls:
        lines.append("Resolve the blocker, then use /delete to retry incomplete release cleanup.")
    return status, "\n".join(lines)


async def pending(conn):
    return (await conn.exec_driver_sql("""
        SELECT s.* FROM finalization_steps s WHERE s.state='queued' AND s.next_at<=?
        AND (s.kind!='workspace' OR NOT EXISTS (SELECT 1 FROM finalization_steps r
            WHERE r.task_id=s.task_id AND r.kind!='workspace' AND r.state!='done'))
        ORDER BY s.next_at,s.task_id,s.step LIMIT 1
    """, (int(time()),))).first()


async def checkpoint(conn, row, parent, candidate):
    await conn.exec_driver_sql("""
        UPDATE finalization_steps SET parent_sha=?,candidate_sha=? WHERE task_id=? AND step=?
    """, (parent, candidate, row.task_id, row.step))


async def finish(conn, row, detail, *, failed=False, retryable=False):
    attempts = row.attempts + 1
    state = "done" if not failed else "queued" if retryable and attempts < 5 else "blocked"
    await conn.exec_driver_sql("""
        UPDATE finalization_steps SET state=?,attempts=?,next_at=?,detail=? WHERE task_id=? AND step=?
    """, (state, attempts, int(time()) + 5 * 2**attempts if state == "queued" else 0,
          detail if state != "queued" else f"Retry pending: {detail}", row.task_id, row.step))
    outcome, report = await describe(conn, row.task_id)
    full = (await conn.exec_driver_sql("SELECT 1 FROM finalization_steps WHERE task_id=? AND step='workspace'",
                                      (row.task_id,))).first()
    if full:
        if outcome == "complete":
            await conn.exec_driver_sql("UPDATE tasks SET state='DONE' WHERE id=? AND state IN ('RELEASED','CLEANING_UP')",
                                       (row.task_id,))
        await announce(conn, row.task_id)
        if outcome in ("complete", "blocked"):
            await task_topics.finish_receipt(conn, row.task_id, outcome)
    elif state == "blocked":
        key = sha256(f"{row.step}:{state}:{detail}".encode()).hexdigest()
        await conn.exec_driver_sql("""
            INSERT OR IGNORE INTO release_events(event_key,task_id,reply) VALUES (?,?,?)
        """, (f"early-cleanup-blocker:{row.task_id}:{key}", row.task_id, f"Task #{row.task_id}\n{report}"))


async def approved_recording(conn, task_id, implementation, approval):
    return (await conn.exec_driver_sql("""
        SELECT s.repo_url,s.branch,s.commit_sha,t.sha256,v.archive
        FROM publication_batches b JOIN draft_runs t ON t.run_id=b.implementation_id AND t.task_id=b.task_id
        JOIN verification_requests q ON q.implementation_id=t.run_id AND q.task_id=t.task_id
        JOIN spec_recordings s ON s.task_id=t.task_id AND s.revision=t.revision AND s.commit_sha=t.spec_commit
        JOIN draft_approvals a ON a.task_id=t.task_id AND a.revision=t.revision AND a.sha256=t.sha256
        JOIN draft_revisions v ON v.task_id=a.task_id AND v.revision=a.revision AND v.sha256=a.sha256
        WHERE b.task_id=? AND b.implementation_id=? AND b.approval=? AND s.commit_url=b.approval
          AND b.state='done' AND t.stage='IMPLEMENTING' AND t.state='completed'
          AND q.state='passed' AND q.revision=t.revision AND q.sha256=t.sha256 AND q.spec_commit=t.spec_commit
    """, (task_id, implementation, approval))).one_or_none()
