"""Project release timelines and the task's editable Telegram message."""

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from time import time

from . import release_targets
from .git_urls import Host, Repository
from .release_versioning import tag_completion, tag_url
from .revision_labels import short


TICK = 15
STAGES = {
    "plan": ("Check release inputs", "Checking release inputs"),
    "fix": ("Fix with Codex", "Fixing CI with Codex"),
    "retry": ("Retry failed jobs", "Retrying failed jobs"),
    "prepare": ("Prepare version", "Preparing version"),
    "rebase": ("Rebase changes", "Rebasing changes"),
    "wait": ("Wait for verification", "Waiting for verification"),
    "image": ("Build verification image", "Building verification image"),
    "test": ("Run tests", "Running tests"),
    "push": ("Update pull request", "Updating pull request"),
    "ci": ("Wait for CI", "Waiting for CI"),
    "merge": ("Merge into master", "Merging into master"),
    "tag": ("Verify tag", "Waiting for release tag"),
    "deploy": ("Deploy to staging", "Deploying to staging"),
    "action": ("Action required", "Action required"),
    "pending": ("Awaiting release", "Awaiting release"),
    "done": ("Released", "Released"),
}
HEADLINES = {
    "plan": ("Plan", "Checking release inputs"), "fix": ("FixCI", "CI repair"),
    "retry": ("Retry", "Retrying failed jobs"), "prepare": ("Vers", "Preparing version"),
    "rebase": ("Rebas", "Rebasing changes"), "wait": ("VWait", "Waiting for verification"),
    "image": ("Image", "Building verification image"), "test": ("Test", "Running tests"),
    "push": ("Push", "Updating pull request"), "ci": ("ChkCI", "Waiting for CI"),
    "merge": ("MrgPR", "Merging into master"), "tag": ("Tag", "Waiting for release tag"),
    "deploy": ("Depl", "Deploying"), "parallel": ("Rlses", "Releasing"),
    "action": ("Act", "Action required"), "cleanup": ("Clean", "Cleaning up"),
    "complete": ("DONE", "Done"), "pending": ("Ready", "Awaiting release"),
}


def duration(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours:02}:" if hours else "") + f"{minutes:02}:{seconds:02}"


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS automatic_release_preflights (
            task_id INTEGER NOT NULL REFERENCES tasks(id), alias TEXT NOT NULL, started INTEGER NOT NULL,
            PRIMARY KEY(task_id,alias)
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS release_progress (
            task_id INTEGER PRIMARY KEY REFERENCES tasks(id), message_id INTEGER,
            generation INTEGER NOT NULL DEFAULT 1, next_attempt_at INTEGER DEFAULT 0,
            retry_at INTEGER NOT NULL DEFAULT 0, last_render TEXT, published_here INTEGER NOT NULL DEFAULT 0
        )
    """)
    if "published_here" not in {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(release_progress)")}:
        await conn.exec_driver_sql("ALTER TABLE release_progress ADD COLUMN published_here INTEGER NOT NULL DEFAULT 0")
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS release_tracks (
            token TEXT PRIMARY KEY REFERENCES release_previews(token),
            task_id INTEGER NOT NULL, alias TEXT NOT NULL, started INTEGER NOT NULL,
            stage TEXT NOT NULL, since INTEGER NOT NULL, durations TEXT NOT NULL DEFAULT '{}',
            plan_sent INTEGER NOT NULL DEFAULT 0
        )
    """)
    await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS tracked_projects ON release_tracks(task_id,alias)")
    interrupted = await conn.exec_driver_sql("DELETE FROM automatic_release_preflights RETURNING task_id")
    for task_id in set(interrupted.scalars()):
        await end_preflight(conn, task_id)
    # Recover every project in a partially released task, including already
    # confirmed siblings. Historical outcomes alone must not queue a message.
    for row in await conn.exec_driver_sql("""
        SELECT p.token FROM release_previews p JOIN tasks t ON t.id=p.task_id
        LEFT JOIN rebases r USING(token) LEFT JOIN release_attempts a USING(token)
        WHERE t.state IN ('IMPLEMENTED','RELEASED','CLEANING_UP','DONE')
          AND (a.id IS NOT NULL OR r.token IS NOT NULL)
          AND json_valid(p.snapshot) AND json_extract(p.snapshot,'$.action')!='rebase'
          AND NOT EXISTS (SELECT 1 FROM release_tracks WHERE token=p.token)
        ORDER BY COALESCE(r.created,unixepoch(a.created_at)),p.rowid
    """):
        await refresh(conn, row.token, recover=True)
    await conn.exec_driver_sql("""
        UPDATE release_events SET next_attempt_at=NULL WHERE next_attempt_at IS NOT NULL
          AND (event_key LIKE 'auto-release:%' OR event_key LIKE 'tag-wait:%'
               OR event_key LIKE '%:DEPLOYING:DEPLOYING' OR event_key LIKE '%:RELEASED:RELEASED')
          AND task_id IN (SELECT task_id FROM release_progress)
    """)


def stage(row, data):
    if row.state == "RELEASED":
        return "done"
    if row.state in ("FAILED", "UNKNOWN"):
        return "action"
    if row.state == "MERGED":
        return "tag" if (data.get("versioning") or {}).get("tag") else "deploy"
    if row.state:
        return "deploy" if row.state == "DEPLOYING" else "merge"
    if data["action"] == "ci_retry" and row.phase in ("PREPARING", "RETRYING", "CI_WAIT"):
        return "ci" if row.phase == "CI_WAIT" else "retry"
    if data["action"] == "ci_fix" and row.phase in ("PREPARING", "ANSWERED", "RESOLVING", "RESOLVED"):
        return "fix"
    if row.phase == "VERIFYING":
        if row.checked == "launched":
            return "test"
        return "image" if row.environment == "building" else "wait"
    if row.phase == "PREPARING":
        if not data.get("current"):
            return "rebase"
        return "wait" if data.get("external_head") else "plan"
    if row.phase in ("ANSWERED", "RESOLVING", "RESOLVED"):
        return "rebase"
    if row.phase in ("VERIFIED", "PUSHING", "CREATING_PR"):
        return "push"
    if row.phase == "UPDATED":
        return "action" if row.conflicted and not row.release_conflicts else "ci"
    return "action"


EVIDENCE = """
    SELECT p.token,p.task_id,p.alias,p.snapshot,r.release_pull,p.automation_id,r.phase,r.conflicted,r.release_conflicts,
           c.state AS checked, c.image,
           e.phase AS environment,e.cache,e.build_started,e.ready,e.test_seconds,
           a.state,a.run_url,a.rollout,a.merge_sha,a.candidate,r.candidate AS checked_sha,
           COALESCE(a.reason,r.reason) AS reason,
           COALESCE(r.created,unixepoch(a.created_at)) AS admitted,
           COALESCE(unixepoch(a.updated_at),r.updated) AS changed
    FROM release_previews p LEFT JOIN rebases r USING(token) LEFT JOIN rebase_checks c USING(token)
    LEFT JOIN verification_environments e USING(run_id) LEFT JOIN release_attempts a USING(token)
"""


async def refresh(conn, token, *, preparing=False, recover=False):
    """Record even short stages in the transaction that changes their evidence."""
    row = (await conn.exec_driver_sql(EVIDENCE + " WHERE p.token=?", (token,))).one()
    data = json.loads(row.snapshot)
    if data.get("action") == "rebase":
        return
    current = "prepare" if preparing else stage(row, data)
    old = (await conn.exec_driver_sql("SELECT * FROM release_tracks WHERE token=?", (token,))).first()
    now = int(time())
    if old is None:
        since = row.changed if recover else now
        if recover and current == "image" and row.build_started:
            since = int(row.build_started)
        await conn.exec_driver_sql("""
            INSERT INTO release_tracks(token,task_id,alias,started,stage,since,plan_sent)
            VALUES(?,?,?,?,?,?,?)
        """, (token, row.task_id, row.alias, row.admitted if recover else now, current, since,
              int(recover and row.phase != "PREPARING")))
        if recover and (row.state in ("RELEASED", "FAILED") or
                        (not row.state and row.phase in ("FAILED", "CANCELLED", "DONE"))):
            return
    elif current != old.stage:
        times = json.loads(old.durations)
        times[old.stage] = times.pop(old.stage, 0) + max(0, now - old.since)
        await conn.exec_driver_sql("""
            UPDATE release_tracks SET stage=?,since=?,durations=? WHERE token=?
        """, (current, now, json.dumps(times), token))
    await schedule(conn, row.task_id)


async def schedule(conn, task_id, *, published=False):
    await conn.exec_driver_sql("""
        INSERT INTO release_progress(task_id,published_here) VALUES(?,?)
        ON CONFLICT(task_id) DO UPDATE SET generation=generation+1, next_attempt_at=0,
            published_here=max(published_here,excluded.published_here)
    """, (task_id, published))


async def end_preflight(conn, task_id):
    await conn.exec_driver_sql("""
        UPDATE release_progress AS p SET generation=generation+1,next_attempt_at=CASE
            WHEN NOT published_here AND message_id IS NULL
                 AND NOT EXISTS (SELECT 1 FROM release_tracks WHERE task_id=p.task_id)
                 AND NOT EXISTS (SELECT 1 FROM release_clicks WHERE task_id=p.task_id AND pending AND started IS NOT NULL)
                 AND NOT EXISTS (SELECT 1 FROM automatic_release_preflights WHERE task_id=p.task_id)
                 AND NOT EXISTS (SELECT 1 FROM release_events WHERE task_id=p.task_id AND event_key LIKE 'auto-blocked:%')
            THEN NULL ELSE 0 END WHERE task_id=?
    """, (task_id,))


@asynccontextmanager
async def automatic_preflight(store, task_id, alias):
    async with store.engine.begin() as conn:
        started = await conn.exec_driver_sql("""
            INSERT OR IGNORE INTO automatic_release_preflights(task_id,alias,started) VALUES(?,?,?)
        """, (task_id, alias, int(time())))
        if started.rowcount:
            await schedule(conn, task_id)
    try:
        yield bool(started.rowcount)
    finally:
        if started.rowcount:
            async with store.engine.begin() as conn:
                await conn.exec_driver_sql("DELETE FROM automatic_release_preflights WHERE task_id=? AND alias=?",
                                           (task_id, alias))
                await end_preflight(conn, task_id)


@dataclass
class Project:
    alias: str
    repository: str
    url: str
    stage: str = "pending"
    version: str | None = None
    previous: str | None = None
    tag: str | None = None
    sha: str | None = None
    reason: str = ""
    elapsed: int = 0
    steps: str = ""
    run_url: str | None = None
    automatic: bool = False
    announce_plan: bool = False
    original_url: str | None = None
    environments: str = ""
    queued: bool = False
    preflight: bool = False

    @property
    def active(self):
        return self.stage not in ("done", "action", "pending")

    @property
    def title(self):
        return self.alias + (f" · v{self.version}" if self.version else "")

    @property
    def summary(self):
        if self.stage == "done":
            return f"✅ Released · {short(self.sha)}"
        if self.stage == "action":
            return f"⚠️ Action required · {self.reason}"
        if self.stage == "pending":
            return "⬜ Awaiting release · Open /details"
        if self.stage == "deploy" and self.environments:
            return self.environments
        if self.queued:
            return f"⬜ CI repair requested · {duration(self.elapsed)}"
        return f"🔄 {STAGES[self.stage][1]} · {duration(self.elapsed)}"

    def buttons(self, multi):
        links = [dict(text=f"{self.alias} PR" if multi else "Pull request", url=self.url)]
        if self.original_url:
            links = [dict(text="Original PR", url=self.original_url), dict(text="Release PR", url=self.url)]
        if self.stage == "ci":
            repo = Repository.parse(self.repository)
            path = "/checks" if repo.host == Host.GITHUB else ""
            links.append(dict(text="View CI", url=self.url + path))
        if self.run_url:
            links.append(dict(text="View deployment", url=self.run_url))
        if self.tag and self.stage == "done":
            links.append(dict(text="View tag", url=tag_url(self.repository, self.tag)))
        return links


def checklist(row, data, project):
    times = json.loads(row.durations)
    last_stage = next(reversed(times), None)
    if row.ready and row.build_started:
        times["image"] = row.ready - row.build_started
    if row.test_seconds is not None:
        times["test"] = row.test_seconds
    steps = []
    if row.stage == "plan" or "plan" in times:
        steps.append("plan")
    recovery = data["action"] in ("ci_fix", "ci_retry")
    if data["action"] == "ci_retry":
        steps.extend(("retry", "ci"))
    if data["action"] == "ci_fix":
        steps.append("fix")
    if data["action"] in ("update", "ci_fix"):
        if not data.get("current"):
            steps.append("rebase")
        if project.version and not recovery:
            steps.append("prepare")
        if recovery or project.version or not data.get("current") or data.get("external_head"):
            if row.stage == "wait" or times.get("wait"):
                steps.append("wait")
            if (row.image or row.verification_image or "").startswith("build://") or row.environment:
                steps.append("image")
            steps.append("test")
        steps.extend(("push", "ci"))
    if data["action"] in ("update", "merge"):
        steps.append("merge")
    if project.tag and not recovery:
        steps.append("tag")
    if not recovery and not tag_completion(data.get("versioning")):
        steps.append("deploy")
    targets = release_targets.saved(row, data)
    lines = []
    current_index = steps.index(row.stage) if row.stage in steps else -1
    for index, key in enumerate(steps):
        text = STAGES[key][0] + (f" {project.tag}" if key == "tag" else "")
        if key == "deploy" and targets:
            lines.append(release_targets.progress(targets))
            continue
        if key == "push" and data.get("supplement"):
            text = "Create release PR"
        if key == "image" and row.cache == "HIT":
            lines.append("✅ Verification image · Cached")
        elif key == row.stage:
            lines.append(project.summary if project.queued else f"🔄 {text} · {duration(project.elapsed)}")
        elif row.phase == "WAITING" and key in ("rebase", "fix"):
            lines.append(f"⏸ {text} · Answer the question in this topic")
        elif key in times:
            failed = row.stage == "action" and row.phase not in ("WAITING", "DONE") and key == last_stage
            icon = "❌" if failed else "✅"
            lines.append(f"{icon} {text} · {duration(times[key])}")
        elif row.stage == "done" or index < current_index:
            lines.append(f"✅ {text}")
        else:
            lines.append(f"⬜ {text}")
    return "\n".join(lines)


@dataclass
class Progress:
    task_id: int
    projects: list[Project]
    elapsed: int
    cleanup: str | None = None

    @property
    def active(self):
        return any(p.active for p in self.projects)

    @property
    def admitted(self):
        return any(p.active and not p.preflight for p in self.projects)

    @property
    def count(self):
        return f"Release progress: {sum(p.stage == 'done' for p in self.projects)}/{len(self.projects)}"

    @property
    def action(self):
        if self.cleanup == "blocked":
            return "⚠️ Cleanup blocked. Open /details for recovery."
        if any(p.stage == "action" for p in self.projects):
            return "Open /details for recovery."
        if any(p.stage == "pending" for p in self.projects):
            return "Open /details to release remaining projects."
        return "No action required."

    @property
    def headline(self):
        if self.cleanup == "complete":
            return "complete"
        if self.cleanup == "blocked" or any(p.stage == "action" for p in self.projects):
            return "action"
        if self.cleanup or all(p.stage == "done" for p in self.projects):
            return "cleanup"
        stages = {p.stage for p in self.projects if p.active}
        if len(stages) == 1:
            return next(iter(stages))
        return "parallel" if stages else "pending"

    @property
    def heading(self):
        return f"Task #{self.task_id} · {HEADLINES[self.headline][1]}"

    def status(self, enabled):
        lines = [self.heading, f"Automation: {'ON' if enabled else 'OFF'}"]
        for p in self.projects:
            lines.extend(("", p.title, p.summary))
        return "\n".join([*lines, "", self.count, self.action])

    def buttons(self):
        return [p.buttons(len(self.projects) > 1) for p in self.projects]

    def render(self, *, details=False):
        mode = "Automatic release" if any(p.automatic for p in self.projects) else "Release"
        lines = [f"🚀 Task #{self.task_id} · {mode}", "", self.count, f"Elapsed: {duration(self.elapsed)}"]
        lines.insert(1, HEADLINES[self.headline][1])
        multi = len(self.projects) > 1
        for p in self.projects:
            title = f"{p.alias} · {p.previous} → {p.version}" if p.previous else p.title
            if p.announce_plan:
                lines.extend(("", f"📦 {p.alias}"))
                version = (f"Version: {p.previous} → {p.version}" if p.previous else f"Release version: {p.version}")
                lines.append(version + (f" · Expected tag: {p.tag}" if p.tag else ""))
            else:
                lines.extend(("", "📦 " + (p.title if multi and not details else title)))
            if p.steps and (details or not multi):
                lines.extend(("", p.steps))
            if (multi or not p.active or not p.steps) and not (details and p.stage == "deploy" and p.environments):
                lines.append(p.summary)
            if details and p.sha:
                lines.append(f"Current commit: {short(p.sha)}")
        lines.extend(("", self.action))
        return "\n".join(lines)


async def load(conn, task_id, now=None):
    now = int(time()) if now is None else now
    rows = (await conn.exec_driver_sql(f"""
        WITH evidence AS ({EVIDENCE} WHERE p.task_id=?)
        SELECT pub.alias AS name,pub.repository,pub.pr_url,b.verification_image,task.state AS task_state,
               t.stage,t.since,t.durations,t.plan_sent,e.*
        FROM publications pub JOIN tasks task ON task.id=pub.task_id
        JOIN publication_batches batch ON batch.task_id=task.id AND batch.state='done'
        LEFT JOIN project_bases b ON b.task_id=pub.task_id AND b.alias=pub.alias
        LEFT JOIN release_tracks t ON t.rowid=(SELECT MAX(rowid) FROM release_tracks
            WHERE task_id=pub.task_id AND alias=pub.alias)
        LEFT JOIN evidence e ON e.token=t.token
        WHERE pub.task_id=? AND pub.phase='confirmed' ORDER BY pub.rowid
    """, (task_id, task_id))).all()
    preflight = dict((await conn.exec_driver_sql("""
        SELECT alias,min(started) FROM (
            SELECT alias,started FROM release_clicks WHERE task_id=? AND pending AND started IS NOT NULL
            UNION ALL SELECT alias,started FROM automatic_release_preflights WHERE task_id=?
        ) GROUP BY alias
    """, (task_id, task_id))).all())
    blockers = {row.event_key.removeprefix(f"auto-blocked:{task_id}:"): row.reply.split("\n", 1)[-1]
                for row in await conn.exec_driver_sql("""
                    SELECT event_key,reply FROM release_events WHERE task_id=? AND event_key LIKE 'auto-blocked:%'
                """, (task_id,))}
    if not any(r.stage for r in rows) and not preflight and not blockers:
        if not rows or rows[0].task_state != "IMPLEMENTED":
            return None
    projects = []
    for row in rows:
        p = Project(row.name, row.repository, row.pr_url)
        projects.append(p)
        if row.name in preflight and row.stage in (None, "action", "pending"):
            p.stage = "plan"
            p.preflight = True
            p.elapsed = now - preflight[row.name]
            continue
        if not row.stage:
            if row.name in blockers:
                p.stage, p.reason = "action", blockers[row.name]
            continue
        data = json.loads(row.snapshot)
        plan = data.get("versioning") or {}
        p.url = data.get("url", p.url)
        if row.release_pull:
            p.original_url = p.url
            p.url = json.loads(row.release_pull)["url"]
        elif data.get("original_pr"):
            p.original_url = data["original_pr"]["url"]
        p.stage = row.stage
        p.queued = p.stage == "fix" and row.phase == "PREPARING"
        p.version = plan.get("version")
        p.previous = plan.get("previous")
        p.tag = plan.get("tag")
        p.run_url = row.run_url
        p.sha = row.candidate or row.merge_sha or row.checked_sha or data.get("head")
        p.automatic = bool(row.automation_id)
        p.announce_plan = p.automatic and bool(p.version) and not row.plan_sent
        p.elapsed = now - row.since
        if row.phase == "WAITING":
            label = "CI fix" if data["action"] == "ci_fix" else "rebase"
            p.reason = f"Answer the {label} question in this topic."
        elif row.release_pull and row.phase == "DONE" and row.stage == "action":
            p.reason = "CI passed. Confirm the release PR or use /details."
        elif row.phase == "UPDATED" and row.stage == "action":
            p.reason = "Review the conflict resolution and confirm Release again."
        else:
            p.reason = row.reason or "Review /details before continuing."
        if targets := release_targets.saved(row, data):
            p.environments = release_targets.progress(targets)
        p.steps = checklist(row, data, p)
    started = (await conn.exec_driver_sql(
        "SELECT min(started) FROM release_tracks WHERE task_id=?", (task_id,))).scalar_one()
    cleanup = (await conn.exec_driver_sql("""
        SELECT CASE WHEN sum(state='blocked') THEN 'blocked'
                    WHEN min(state='done') AND sum(step='workspace') THEN 'complete' ELSE 'pending' END
        FROM finalization_steps WHERE task_id=? HAVING count(*)>0
    """, (task_id,))).scalar_one_or_none()
    if rows and rows[0].task_state == "DONE":
        cleanup = "complete"
    elif rows and rows[0].task_state == "CLEANING_UP" and not cleanup:
        cleanup = "pending"
    end = now if any(p.active for p in projects) else max((r.since for r in rows if r.stage), default=now)
    starts = [*preflight.values(), *([started] if started is not None else [])]
    return Progress(task_id, projects, end - min(starts, default=end), cleanup)


async def operations(store, message):
    """Read operations in this topic's scope. Match both alias and repository."""
    async with store.engine.connect() as conn:
        await conn.exec_driver_sql("BEGIN")
        task_id = (await conn.exec_driver_sql(
            "SELECT id FROM tasks WHERE chat_id=? AND thread_id=?",
            (message.chat_id, message.thread_id))).scalar_one_or_none()
        if message.thread_id != 1 and task_id is None:
            return {}
        rows = await conn.exec_driver_sql("""
            SELECT t.id FROM task_topics t
            WHERE t.chat_id=? AND NOT t.missing AND
                ((? IS NULL AND t.state IN ('IMPLEMENTED','RELEASED','CLEANING_UP')) OR
                 (t.id=? AND t.state IN ('IMPLEMENTED','RELEASED','CLEANING_UP','DONE')))
            ORDER BY t.id DESC
        """, (message.chat_id, task_id, task_id))
        result = {}
        active = set()
        for row in rows:
            progress = await load(conn, row.id)
            if not progress:
                continue
            for p in progress.projects:
                if (task_id is None and p.stage in ("done", "pending")
                        and progress.headline not in ("action", "cleanup")):
                    continue
                key = (p.alias, Repository.parse(p.repository))
                if key in result and (not p.active or key in active):
                    continue
                if p.active:
                    active.add(key)
                version = f" · v{p.version}" if p.version else ""
                headline = HEADLINES[progress.headline][1]
                detail = p.summary if p.stage != "done" else progress.action
                result[key] = f"Task #{row.id}{version} · {headline}\n   {detail}"
        for row in await conn.exec_driver_sql("""
            SELECT b.alias,b.url,b.state,b.environment,unixepoch(b.created_at) AS started FROM rollbacks b
            JOIN service_claims c ON c.owner=b.token WHERE b.chat_id=? AND (?=1 OR b.thread_id=?)
        """, (message.chat_id, message.thread_id, message.thread_id)):
            elapsed = f" · {duration(time() - row.started)}" if row.started else ""
            result[(row.alias, Repository.parse(row.url))] = (
                "⚠️ Rollback outcome unknown · Contact an operator" if row.state == "unknown"
                else f"🔄 Rolling back {row.environment}{elapsed}")
        return result
