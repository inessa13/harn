"""Project release timelines and the task's editable Telegram message."""

import json
from dataclasses import dataclass
from time import time

from . import release_targets
from .git_urls import Host, Repository
from .release_versioning import tag_completion, tag_url
from .revision_labels import short


TICK = 15
STAGES = {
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


def duration(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours:02}:" if hours else "") + f"{minutes:02}:{seconds:02}"


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS release_progress (
            task_id INTEGER PRIMARY KEY REFERENCES tasks(id), message_id INTEGER,
            generation INTEGER NOT NULL DEFAULT 1, next_attempt_at INTEGER DEFAULT 0,
            retry_at INTEGER NOT NULL DEFAULT 0, last_render TEXT
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS release_tracks (
            token TEXT PRIMARY KEY REFERENCES release_previews(token),
            task_id INTEGER NOT NULL, alias TEXT NOT NULL, started INTEGER NOT NULL,
            stage TEXT NOT NULL, since INTEGER NOT NULL, durations TEXT NOT NULL DEFAULT '{}',
            plan_sent INTEGER NOT NULL DEFAULT 0
        )
    """)
    await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS tracked_projects ON release_tracks(task_id,alias)")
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
        if data.get("versioning"):
            return "prepare"
        return "wait" if data.get("external_head") else "push"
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
    await conn.exec_driver_sql("""
        INSERT INTO release_progress(task_id) VALUES(?)
        ON CONFLICT(task_id) DO UPDATE SET generation=generation+1, next_attempt_at=0
    """, (row.task_id,))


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
            lines.append(f"🔄 {text} · {duration(project.elapsed)}")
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

    def status(self, enabled):
        state = "Releasing"
        if self.cleanup == "complete":
            state = "Done"
        elif self.cleanup == "blocked" or any(p.stage == "action" for p in self.projects):
            state = "Action required"
        elif all(p.stage == "done" for p in self.projects):
            state = "Cleaning up"
        elif not self.active:
            state = "Awaiting release"
        lines = [f"Task #{self.task_id} · {state}", f"Automation: {'ON' if enabled else 'OFF'}"]
        for p in self.projects:
            lines.extend(("", p.title, p.summary))
        return "\n".join([*lines, "", self.count, self.action])

    def buttons(self):
        return [p.buttons(len(self.projects) > 1) for p in self.projects]

    def render(self, *, details=False):
        mode = "Automatic release" if any(p.automatic for p in self.projects) else "Release"
        lines = [f"🚀 Task #{self.task_id} · {mode}", "", self.count, f"Elapsed: {duration(self.elapsed)}"]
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
            if (multi or not p.active) and not (details and p.stage == "deploy" and p.environments):
                lines.append(p.summary)
            if details and p.sha:
                lines.append(f"Current commit: {short(p.sha)}")
        lines.extend(("", self.action))
        return "\n".join(lines)


async def load(conn, task_id, now=None):
    now = int(time()) if now is None else now
    rows = (await conn.exec_driver_sql(f"""
        WITH evidence AS ({EVIDENCE} WHERE p.task_id=?)
        SELECT pub.alias AS name,pub.repository,pub.pr_url,b.verification_image,
               t.stage,t.since,t.durations,t.plan_sent,e.*
        FROM publications pub LEFT JOIN project_bases b ON b.task_id=pub.task_id AND b.alias=pub.alias
        LEFT JOIN release_tracks t ON t.rowid=(SELECT MAX(rowid) FROM release_tracks
            WHERE task_id=pub.task_id AND alias=pub.alias)
        LEFT JOIN evidence e ON e.token=t.token
        WHERE pub.task_id=? ORDER BY pub.rowid
    """, (task_id, task_id))).all()
    if not any(r.stage for r in rows):
        return None
    projects = []
    for row in rows:
        p = Project(row.name, row.repository, row.pr_url)
        projects.append(p)
        if not row.stage:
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
    end = now if any(p.active for p in projects) else max(r.since for r in rows if r.stage)
    return Progress(task_id, projects, end - started, cleanup)


async def operations(store, message):
    """Read operations in this topic's scope. Match both alias and repository."""
    async with store.engine.connect() as conn:
        await conn.exec_driver_sql("BEGIN")
        task_id = (await conn.exec_driver_sql(
            "SELECT id FROM tasks WHERE chat_id=? AND thread_id=?",
            (message.chat_id, message.thread_id))).scalar_one_or_none()
        rows = await conn.exec_driver_sql("""
            SELECT t.id,r.alias FROM task_topics t JOIN release_tracks r ON r.task_id=t.id
            JOIN service_claims c ON c.owner=r.token
            WHERE t.chat_id=? AND t.state='IMPLEMENTED' AND NOT t.missing AND (? IS NULL OR t.id=?)
            ORDER BY t.id
        """, (message.chat_id, task_id, task_id))
        result = {}
        owners = {}
        for row in rows:
            owners.setdefault(row.id, set()).add(row.alias)
        for owner, aliases in owners.items():
            progress = await load(conn, owner)
            if not progress:
                continue
            for p in progress.projects:
                if p.alias not in aliases or p.stage in ("done", "pending"):
                    continue
                key = (p.alias, Repository.parse(p.repository))
                version = f" · v{p.version}" if p.version else ""
                result[key] = f"Task #{owner}{version}\n   {p.summary}"
        if task_id is None:
            for row in await conn.exec_driver_sql("""
                SELECT b.alias,b.url,b.state,b.environment,unixepoch(b.created_at) AS started FROM rollbacks b
                JOIN service_claims c ON c.owner=b.token WHERE b.chat_id=?
            """, (message.chat_id,)):
                elapsed = f" · {duration(time() - row.started)}" if row.started else ""
                result[(row.alias, Repository.parse(row.url))] = (
                    "⚠️ Rollback outcome unknown · Contact an operator" if row.state == "unknown"
                    else f"🔄 Rolling back {row.environment}{elapsed}")
        return result
