"""Member-initiated Actions recovery on the verified publication chain."""

import asyncio
import json
from time import time
from uuid import uuid4

from . import github_actions as actions
from . import rebase_runs, release_runs, task_releases
from .catalog import CatalogUnavailable
from .interfaces import Blocked, Failure, ProviderError, PullState

STALE = "CI action unavailable or changed. Open /details for current checks."
ACTIONS = {"fix": "Fix with Codex", "retry": "Retry CI"}
UNCERTAIN = "Retry outcome unknown. Checking GitHub without resubmitting. Ask an operator to check the run."


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS ci_failures (
            id TEXT PRIMARY KEY, task_id INTEGER NOT NULL, alias TEXT NOT NULL,
            generation INTEGER NOT NULL, evidence TEXT NOT NULL,
            created INTEGER NOT NULL DEFAULT (unixepoch()),
            operation TEXT UNIQUE REFERENCES release_previews(token)
        )
    """)


def eligible(p):
    return (not p.broken and p.state in ("PENDING", "FAILED") and not p.candidate and not p.merge_sha
            and actions.supported(p.repository))


def summary(p, evidence):
    lines = [f"❌ Task #{p.task_id} · Release blocked"]
    plan = json.loads(p.rebase.snapshot).get("versioning") if p.rebase else None
    version = f" · v{plan['version']}" if plan and plan.get("version") else ""
    lines.extend([f"{p.alias}{version} · {p.sha[:7]}", "", "GitHub Actions failed"])
    for job in evidence["jobs"]:
        lines.extend((job["name"], job["excerpt"][:360] or "Log details unavailable."))
    lines.append(f"Workflow run {evidence['id']} · attempt {evidence['attempt']}")
    lines.append(f"PR #{p.pr_number} · No merge performed.")
    return "\n".join(lines)


async def offer(conn, p, evidence):
    generation = await release_runs.generation(conn, release_runs.service(p.repository))
    if (generation is None or not eligible(p) or p.pr_number != evidence["number"] or p.sha != evidence["head"]
            or await release_runs.discard_accepted(conn, p.task_id)):
        return []
    key = uuid4().hex
    await conn.exec_driver_sql("""
        INSERT INTO ci_failures(id,task_id,alias,generation,evidence) VALUES (?,?,?,?,?)
    """, (key, p.task_id, p.alias, generation, json.dumps(evidence)))
    return [[dict(text="🔧 Fix with Codex", callback_data=f"ci:fix:{key}"),
             dict(text="🔄 Retry CI", callback_data=f"ci:retry:{key}")],
            [dict(text="View CI", url=evidence["url"]), dict(text="View PR", url=p.pr_url)]]


async def inspect(settings, p, master=None):
    if not eligible(p):
        raise Blocked(STALE)
    api, _ = await task_releases.adapters(settings, p)
    live = await task_releases.inspect(api, p)
    if (live.pr.state != PullState.OPEN or live.draft or not live.current_base
            or master and live.master != master):
        raise Blocked(STALE)
    if live.conflict:
        raise Blocked("The PR has merge conflicts. Review the branch before retrying.")
    head, target = await asyncio.gather(task_releases.source_tip(api, p.source),
                                        task_releases.source_tip(api, "master"))
    if (head, target) != (p.sha, live.master):
        raise Blocked("Remote branches changed. Review /details.")
    return api, live, await actions.current(api, live)


async def details(settings, store, p):
    """Discover failures even when no Actions evidence existed before the upgrade."""
    if p.busy or not eligible(p):
        return "", []
    try:
        async with asyncio.timeout(20):
            api, live, runs = await inspect(settings, p)
            await actions.evaluate(api, live, runs)
    except actions.Failed as failure:
        async with store.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            buttons = await offer(conn, p, failure.evidence)
        if buttons:
            return summary(p, failure.evidence), buttons
    except (ProviderError, Blocked) as exc:
        return task_releases.diagnostic(exc), []
    except (OSError, TimeoutError, ValueError, CatalogUnavailable):
        return "Actions unavailable. Check GitHub access and the catalog.", []
    return "", []


def matches(run, evidence):
    return (run and run.id == evidence["id"] and run.attempt == evidence["attempt"]
            and run.conclusion == evidence["conclusion"] and run.conclusion in ("failure", "timed_out"))


async def validate(settings, p, data):
    api, live, runs = await inspect(settings, p, data["master"])
    evidence = data["ci"]
    run = runs.get(evidence["workflow"])
    if (not matches(run, evidence) or p.sha != data["head"] or p.repository != data["repository"]
            or p.pr_number != data["number"] or p.pr_url != data["url"] or p.source != data["source"]
            or p.approval != data["approval"]):
        raise Blocked(STALE)
    return api, live, run


async def callback(settings, store, message, data, message_id):
    from .release_controls import callbacks

    parts = data.split(":")
    if (len(parts) != 3 or parts[1] not in ACTIONS
            or not message.is_allowed(settings.chat_id, settings.allowed_user_ids)):
        return STALE
    _, mode, key = parts
    async with store.engine.connect() as conn:
        row = (await conn.exec_driver_sql("""
            SELECT f.*,m.markup FROM ci_failures f JOIN tasks t ON t.id=f.task_id
            JOIN release_messages m USING(chat_id,thread_id)
            WHERE f.id=? AND t.chat_id=? AND t.thread_id=? AND t.state='IMPLEMENTED'
                AND m.message_id=? AND f.operation IS NULL
        """, (key, message.chat_id, message.thread_id, message_id))).first()
    if not row or data not in callbacks(row.markup):
        return STALE
    evidence = json.loads(row.evidence)
    try:
        p, version = await task_releases.lookup(store, message, alias=row.alias)
        if (version != row.generation or p.sha != evidence["head"] or p.pr_number != evidence["number"]
                or p.task_id != row.task_id):
            return STALE
        snapshot = dict(action="ci_" + mode, ci=evidence, task=p.task_id, alias=p.alias, repository=p.repository,
                        approval=p.approval, source=p.source, target="master", number=p.pr_number, url=p.pr_url,
                        head=p.sha, master=evidence["master"], current=True)
        if p.rebase and (plan := json.loads(p.rebase.snapshot).get("versioning")):
            snapshot["versioning"] = plan
        async with asyncio.timeout(15):
            await validate(settings, p, snapshot)
    except (Blocked, ProviderError, CatalogUnavailable) as exc:
        return task_releases.diagnostic(exc)[:190]
    except (TimeoutError, OSError):
        return "Could not verify current Actions checks. Open /details to retry."
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        current = (await conn.exec_driver_sql("""
            SELECT m.markup FROM ci_failures f JOIN release_messages m ON m.chat_id=? AND m.message_id=?
            WHERE f.id=? AND f.operation IS NULL AND m.thread_id=? AND m.close_update IS NULL
        """, (message.chat_id, message_id, key, message.thread_id))).first()
        if not current or data not in callbacks(current.markup):
            return STALE
        if await release_runs.generation(conn, release_runs.service(p.repository)) != version:
            return STALE
        token = await release_runs.save_preview(conn, message, p, version, snapshot, origin_update=message.update_id)
        if not await release_runs.consume_locked(conn, message, token, True):
            return STALE
        await conn.exec_driver_sql("UPDATE ci_failures SET operation=? WHERE id=?", (token, key))
        if mode == "fix":
            rows = [[button for button in line if button.get("callback_data") not in
                     {f"ci:fix:{key}", f"ci:retry:{key}"}] for line in json.loads(current.markup)["inline_keyboard"]]
            await conn.exec_driver_sql("""
                UPDATE release_messages SET markup=?,revision=revision+1,edit_at=COALESCE(edit_at,0)
                WHERE chat_id=? AND message_id=?
            """, (json.dumps(dict(inline_keyboard=[line for line in rows if line])), message.chat_id, message_id))
            await conn.exec_driver_sql("""
                INSERT INTO release_events(event_key,task_id,reply) VALUES(?,?,?)
            """, (f"ci-fix-requested:{key}", p.task_id,
                  f"{p.alias} · Fix with Codex requested. Follow progress in /status."))
    return ACTIONS[mode] + " requested. Follow progress in /status."


async def submit(settings, store, row, p):
    api, _, run = await validate(settings, p, json.loads(row.snapshot))
    async with store.engine.begin() as conn:
        sending = await rebase_runs.move(conn, row, "RETRYING")
    if not sending:
        return
    try:
        await actions.retry(api, run)
    except ProviderError as exc:
        if exc.kind != Failure.UNCERTAIN:
            async with store.engine.begin() as conn:
                await rebase_runs.move(conn, sending, "INTERRUPTED", reason=task_releases.diagnostic(exc))
            return
    except Exception:
        # The POST may have reached GitHub. Only remote evidence may resolve it.
        return


async def monitor(settings, store, row, p):
    """Only accept CI for a submitted retry after its attempt number advances."""
    data = json.loads(row.snapshot)
    old = data["ci"]
    retry = data["action"] == "ci_retry"
    api, live, runs = await inspect(settings, p, row.master)
    run = runs.get(old["workflow"])
    if retry and row.phase in ("RETRYING", "RETRY_UNKNOWN"):
        if run and run.id != old["id"]:
            raise Blocked("The workflow was superseded. Review /details.")
        if not run or run.attempt <= old["attempt"]:
            if row.phase == "RETRYING" and time() - row.updated >= 90:
                async with store.engine.begin() as conn:
                    result = await rebase_runs.move(conn, row, "RETRY_UNKNOWN", reason=UNCERTAIN)
                    if result:
                        await rebase_runs.notice(conn, result, UNCERTAIN)
            return
    elif retry and (not run or run.id != old["id"] or run.attempt != json.loads(row.context)["attempt"]):
        raise Blocked("The workflow attempt changed. Review /details.")
    if (await actions.evaluate(api, live, runs) and run and run.conclusion == "success"
            and set(old["workflows"]).issubset(runs)):
        return True
    if retry and row.phase != "CI_WAIT":
        async with store.engine.begin() as conn:
            await rebase_runs.move(conn, row, "CI_WAIT", context=json.dumps(dict(attempt=run.attempt)), reason=None)
    elif time() - row.updated >= 1800:
        raise Blocked("Still waiting for current CI. Check the PR before confirming Release.")
    return False
