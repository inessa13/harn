"""Telegram release browsing and confirmation in the configured forum."""

import asyncio
import re
from hashlib import sha256
from secrets import token_hex

from aiogram.types import InlineKeyboardButton as Button
from aiogram.types import InlineKeyboardMarkup

from . import rebases, rollback_runs, task_releases
from .catalog import CatalogUnavailable, load_catalog, project_url
from .commands import available_aliases
from .deployments import Deployments, current
from .git_urls import Repository
from .interfaces import Blocked, Failure, ProviderError
from .revision_labels import label, labels, short

UNCONFIGURED = "Deployment is not configured"
UNAVAILABLE = "This rollback is unavailable or already handled."
PAGE_SIZE = 10


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows).model_dump_json(exclude_none=True) if rows else None


def project_key(alias, url):
    return sha256(f"{alias}\0{url}".encode()).hexdigest()[:16]


def describe(release, active, revision=None):
    when = release.date.strftime("%b %d, %H:%M")
    icon = {"success": "✅", "failure": "❌", "error": "❌"}.get(release.state, "⏳")
    suffix = ""
    if release == active:
        icon, suffix = "🟢", " · Current"
    return f"{icon} {revision or short(release.sha)} · {when}{suffix}"


async def summary(alias, entry, settings):
    try:
        repo = Repository.parse(project_url(entry))
        api = Deployments(repo, settings)
        history = await api.history(limit=1)
        active = current(history)
        status = (describe(active, active, await label(settings, repo, active.sha)) if active
                  else ("No successful deployments" if history else UNCONFIGURED))
    except ValueError:
        status = UNCONFIGURED
    except ProviderError as exc:
        status = str(exc)
    return f"{alias} · {status}"


async def page(alias, repo, history, number, settings=None):
    active = current(history)
    key = project_key(alias, repo.url)
    end = number * PAGE_SIZE
    entries = history[end - PAGE_SIZE:end]
    if not entries:
        return "No releases on this page.", None
    revisions = await labels(settings, repo, (entry.sha for entry in entries))
    lines = [f"{alias} · staging · UTC · Page {number}"]
    buttons = []
    shown = set()
    for entry in entries:
        title = entry.title.splitlines()[0][:110] if entry.title else ""
        if entry.state in ("failure", "error"):
            title = "Deployment failed"
        revision = revisions[entry.sha]
        lines.append(describe(entry, active, revision) + (f"\n   {title}" if title else ""))
        if entry.state == "success" and entry.sha != active.sha and entry.sha not in shown:
            shown.add(entry.sha)
            buttons.append([Button(text=f"Rollback to {revision}", callback_data=f"rel:t:{key}:{entry.sha}")])
    navigation = []
    if number > 1:
        navigation.append(Button(text="Previous", callback_data=f"rel:p:{key}:{number - 1}"))
    if len(history) > end:
        navigation.append(Button(text="Next", callback_data=f"rel:p:{key}:{number + 1}"))
    if navigation:
        buttons.append(navigation)
    buttons.append([Button(text="Cancel", callback_data=f"rel:h:{token_hex(16)}")])
    return "\n\n".join(lines), keyboard(buttons)


async def propose(store, message, alias, repo, history, prefix, settings=None):
    active = current(history)
    if not active:
        return "No successful deployments.", None
    targets = {item.sha for item in history if item.state == "success" and item.sha != active.sha
               and item.sha.startswith(prefix)}
    if prefix and (len(targets) > 1 or (targets and active.sha.startswith(prefix))):
        return "Ambiguous commit. Use a longer SHA.", None
    if not targets:
        return "No matching successful release with a different SHA.", None
    target = next(item.sha for item in history if item.sha in targets)
    token = await rollback_runs.propose(store, message, alias, repo, active, history[0], target)
    if not token:
        return "A release or rollback is active or unresolved for this service.", None
    revisions = await labels(settings, repo, (active.sha, target))
    text = (f"⚠️ Confirm rollback\n\nProject: {alias}\nEnvironment: staging\n\n"
            f"Current: {revisions[active.sha]}\nTarget:  {revisions[target]}\n\n"
            "The application will be redeployed.\nDatabase contents will be preserved.")
    return text, keyboard([[Button(text="Confirm rollback", callback_data=f"rel:y:{token}"),
                            Button(text="Cancel", callback_data=f"rel:n:{token}")]])


RESTRICTED = "History is limited to registered projects in this task. The project is unavailable."


async def scope(store, message, catalog):
    task = await store.task(message.chat_id, message.thread_id)
    if not task:
        return catalog, []
    allowed, missing = {}, []
    for alias, original in task.projects.items():
        url = project_url(catalog.get(alias, {}))
        try:
            if url and Repository.parse(url) == Repository.parse(original):
                allowed[alias] = catalog[alias]
                continue
        except ValueError:
            pass
        missing.append(f"{alias} · Registered repository unavailable")
    return allowed, missing


async def browse(settings, store, message, catalog, command, args):
    if command == "releases":
        available, missing = await scope(store, message, catalog)
        if available is not catalog and args and args[0] not in available:
            return RESTRICTED, None
        catalog = available
    if command == "releases" and not args:
        lines = await asyncio.gather(*(summary(alias, catalog[alias], settings)
                                       for alias in available_aliases(catalog)))
        return "\n".join(["Latest staging releases · UTC", *lines, *missing]), None
    arg = args[1] if len(args) == 2 else ""
    if command == "releases":
        if len(args) > 2 or (arg and not re.fullmatch("[1-9][0-9]{0,6}", arg)):
            return "Usage: /releases [project [page]]", None
        number = int(arg or 1)
    elif not args or len(args) > 2 or (arg and not re.fullmatch("[a-fA-F0-9]{4,40}", arg)):
        return "Usage: /rollback project [SHA]", None
    alias = args[0]
    url = project_url(catalog.get(alias, {}))
    if not url:
        return UNCONFIGURED, None
    try:
        repo = Repository.parse(url)
    except ValueError:
        return UNCONFIGURED, None
    api = Deployments(repo, settings)
    if command == "releases":
        history = await api.history(limit=number * PAGE_SIZE + 1)
        return await page(alias, repo, history, number, settings) if history else (UNCONFIGURED, None)
    history = await api.history(prefix=arg.lower())
    if not history:
        return UNCONFIGURED, None
    return await propose(store, message, alias, repo, history, arg.lower(), settings)


async def decide(settings, store, message, token, confirm):
    row = await rollback_runs.pending(store, message, token)
    if not row:
        return UNAVAILABLE
    if not confirm:
        return "Rollback cancelled." if await rollback_runs.claim(store, token, "cancelled") else UNAVAILABLE
    catalog = await asyncio.to_thread(load_catalog, settings)
    valid = project_url(catalog.get(row.alias, {})) == row.url
    if valid:
        revision = await label(settings, row.url, row.target)
        api = Deployments(Repository.parse(row.url), settings)
        history = await api.history(prefix=row.target)
        active = current(history)
        valid = (active and active.id == row.current_id and active.sha == row.current_sha
                 and history[0].id == row.latest_id and history[0].state == row.latest_state
                 and any(r.sha == row.target and r.state == "success" for r in history))
    if not valid:
        await rollback_runs.claim(store, token, "stale")
        return "Release history changed. Request a new rollback."
    if not await rollback_runs.claim(store, token, "dispatching"):
        return UNAVAILABLE
    try:
        run = await api.dispatch(row.target)
    except ProviderError as exc:
        unknown = exc.kind == Failure.UNCERTAIN
        text = rollback_runs.UNKNOWN if unknown else f"Rollback rejected. {exc}"
        await rollback_runs.dispatched(store, row, "unknown" if unknown else "rejected", text, revision=revision)
    else:
        markup = keyboard([[Button(text="View deployment", url=run.url)]])
        await rollback_runs.dispatched(store, row, "running", "🚀 Rollback started", run, markup, revision=revision)
    return None


async def callback(settings, store, message, data):
    if await store.was_processed(message.update_id):
        return UNAVAILABLE
    _, action, *args = data.split(":")
    try:
        if action == "k" and len(args)==1 and message.is_allowed(settings.chat_id, settings.allowed_user_ids):
            return await rebases.cancel(store, message, args[0])
        if action in ("y", "n") and len(args) == 1:
            return await decide(settings, store, message, args[0], action == "y")
        if action not in ("p", "t") or len(args) != 2:
            return UNAVAILABLE
        catalog = await asyncio.to_thread(load_catalog, settings)
        allowed, _ = await scope(store, message, catalog)
        for alias in available_aliases(allowed):
            if project_key(alias, project_url(catalog[alias])) == args[0]:
                command = "releases" if action == "p" else "rollback"
                text, markup = await browse(settings, store, message, catalog, command, [alias, args[1]])
                await store.queue_reply(message, text, markup=markup)
                return None
        return RESTRICTED if allowed is not catalog else UNAVAILABLE
    except Blocked as exc:
        return str(exc)
    except CatalogUnavailable:
        return "The project catalog is temporarily unavailable."
    except ProviderError as exc:
        return str(exc)
