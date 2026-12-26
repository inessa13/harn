"""Telegram release browsing and confirmation in the configured forum."""

import asyncio
import re
from hashlib import sha256
from secrets import token_hex

from aiogram.types import InlineKeyboardButton as Button
from aiogram.types import InlineKeyboardMarkup

from . import rebases, release_progress, release_versioning, rollback_runs, task_releases
from .catalog import CatalogUnavailable, load_catalog, project_url
from .commands import available_aliases
from .deployments import Deployments, current
from .git_providers import GitHub
from .git_urls import Repository
from .interfaces import Blocked, Failure, ProviderError
from .revision_labels import label, labels, short

UNCONFIGURED = "Deployment is not configured"
UNAVAILABLE = "This rollback is unavailable or already handled."
PAGE_SIZE = 5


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


def uses_tags(repo, entry):
    policy = release_versioning.resolve(repo, entry)
    return bool(policy and getattr(release_versioning.handler(repo, policy), "completion", "staging") == "tag")


def no_rollback(alias):
    return f"{alias} uses Git tag releases.\nRollback is unavailable for this project."


async def summary(alias, entry, settings, operations):
    operation = ""
    try:
        repo = Repository.parse(project_url(entry))
        operation = operations.get((alias, repo), "")
        if uses_tags(repo, entry):
            entries, _ = await GitHub(repo, settings).tag_history(limit=1)
            latest = f"🟢 {entries[0].tag} · {short(entries[0].sha)}" if entries else "No stable releases"
            status = f"Git tags\n{latest}"
        else:
            history = await Deployments(repo, settings).history(limit=1)
            active = current(history)
            status = (f"Staging\n{describe(active, active, await label(settings, repo, active.sha))}" if active
                      else ("No successful deployments" if history else UNCONFIGURED))
    except ValueError:
        status = UNCONFIGURED
    except (ProviderError, Blocked) as exc:
        status = str(exc)
    return f"{alias} · {status}" + (f"\n{operation}" if operation else "")


def navigation(key, number, more, actions=None):
    row = list(actions or ())
    if number > 1:
        row.append(Button(text="Previous", callback_data=f"rel:p:{key}:{number - 1}"))
    if more:
        row.append(Button(text="Next", callback_data=f"rel:p:{key}:{number + 1}"))
    return ([row] if row else []) + [[Button(text="Cancel", callback_data=f"rel:h:{token_hex(16)}")]]


async def tag_page(alias, repo, number, settings):
    end = number * PAGE_SIZE
    entries, total = await GitHub(repo, settings).tag_history(end - PAGE_SIZE, PAGE_SIZE)
    if not entries:
        return ("No releases on this page." if total else "No stable Git tag releases."), None
    lines = [f"📦 {alias} · Git tags\nUTC · Page {number}"]
    buttons = []
    for index, entry in enumerate(entries):
        latest = number == 1 and index == 0
        lines.append(f"{'🟢' if latest else '✅'} {entry.tag} · {short(entry.sha)}"
                     f"{' · Latest' if latest else ''}\n   {entry.date:%b %d, %H:%M}")
        buttons.append([Button(text=f"View {entry.tag}", url=release_versioning.tag_url(repo.url, entry.tag))])
    buttons.extend(navigation(project_key(alias, repo.url), number, total > end))
    return "\n\n".join(lines), keyboard(buttons)


def page_key(history, entries):
    active = current(history)
    inputs = (active.sha if active else None, [(entry.id, entry.sha, entry.state) for entry in entries])
    return sha256(repr(inputs).encode()).hexdigest()[:20]


def page_labels(entries):
    groups = {}
    for entry in entries:
        groups.setdefault(short(entry.sha), {}).setdefault(entry.sha, None)
    return {sha: prefix if len(group) == 1 else f"{prefix} #{index}"
            for prefix, group in groups.items() for index, sha in enumerate(group, 1)}


def rollback_targets(key, active, entries):
    targets = list(dict.fromkeys(entry.sha for entry in entries
                                if active and entry.state == "success" and entry.sha != active.sha))
    revisions = page_labels(entries)
    buttons = [Button(text=revisions[target], callback_data=f"rel:t:{key}:{target}") for target in targets]
    return [buttons[offset:offset + 3] for offset in range(0, len(buttons), 3)]


async def page(alias, repo, history, number, settings=None):
    active = current(history)
    key = project_key(alias, repo.url)
    end = number * PAGE_SIZE
    entries = history[end - PAGE_SIZE:end]
    if not entries:
        return "No releases on this page.", None
    revisions = await labels(settings, repo, (entry.sha for entry in entries))
    prefixes = page_labels(entries)
    lines = [f"{alias} · staging · UTC · Page {number}"]
    buttons = []
    for entry in entries:
        title = entry.title.splitlines()[0][:110] if entry.title else ""
        if entry.state in ("failure", "error"):
            title = "Deployment failed"
        revision = revisions[entry.sha]
        prefix = short(entry.sha)
        revision = (prefixes[entry.sha] if revision == prefix else
                    revision.removesuffix(f" ({prefix})") + f" ({prefixes[entry.sha]})")
        lines.append(describe(entry, active, revision) + (f"\n   {title}" if title else ""))
    rollback = Button(text="Rollback", callback_data=f"rel:r:{key}:{number}:{page_key(history, entries)}")
    buttons.extend(navigation(key, number, len(history) > end, [rollback]))
    return "\n\n".join(lines), keyboard(buttons)


async def reveal(settings, store, message, data, saved):
    _, _, key, number, expected = data.split(":")
    catalog = await asyncio.to_thread(load_catalog, settings)
    allowed, _ = await scope(store, message, catalog)
    alias = next((name for name in available_aliases(allowed) if project_key(name, project_url(allowed[name])) == key), None)
    if alias is None:
        return RESTRICTED
    repo = Repository.parse(project_url(allowed[alias]))
    if uses_tags(repo, allowed[alias]):
        return no_rollback(alias)
    end = int(number) * PAGE_SIZE
    history = await Deployments(repo, settings).history(limit=end + 1)
    entries = history[end - PAGE_SIZE:end]
    if page_key(history, entries) != expected:
        return "Release history changed. Reopen the project history."
    targets = rollback_targets(key, current(history), entries)
    if not targets:
        return "There is no eligible rollback target on this page."
    original = InlineKeyboardMarkup.model_validate_json(saved.markup)
    controls = [[button for button in row if button.callback_data != data] for row in original.inline_keyboard]
    markup = keyboard(targets + [row for row in controls if row])
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        fresh = (await conn.exec_driver_sql("""
            SELECT 1 FROM release_messages WHERE chat_id=? AND thread_id=? AND message_id=? AND revision=?
              AND close_update IS NULL
        """, (message.chat_id, message.thread_id, saved.message_id, saved.revision))).first()
        if not fresh or not await store.save_topic_update(conn, message):
            return UNAVAILABLE
        await conn.exec_driver_sql("""
            UPDATE release_messages SET markup=?,revision=revision+1,edit_at=0 WHERE chat_id=? AND message_id=?
        """, (markup, message.chat_id, saved.message_id))
    return None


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
    if command == "rel":
        available, missing = await scope(store, message, catalog)
        if available is not catalog and args and args[0] not in available:
            return RESTRICTED, None
        catalog = available
    if command == "rel" and not args:
        operations = await release_progress.operations(store, message)
        lines = await asyncio.gather(*(summary(alias, catalog[alias], settings, operations)
                                       for alias in available_aliases(catalog)))
        return "\n\n".join(["📦 Latest releases · UTC", *lines, *missing]), None
    arg = args[1] if len(args) == 2 else ""
    if command == "rel":
        if len(args) > 2 or (arg and not re.fullmatch("[1-9][0-9]{0,6}", arg)):
            return "Usage: /rel [project [page]]", None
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
    tagged = uses_tags(repo, catalog[alias])
    if command == "rel":
        if tagged:
            text, markup = await tag_page(alias, repo, number, settings)
        else:
            history = await Deployments(repo, settings).history(limit=number * PAGE_SIZE + 1)
            text, markup = await page(alias, repo, history, number, settings) if history else (UNCONFIGURED, None)
        operation = (await release_progress.operations(store, message)).get((alias, repo))
        return (f"{text}\n\n{operation}" if operation else text), markup
    if tagged:
        return no_rollback(alias), None
    history = await Deployments(repo, settings).history(prefix=arg.lower())
    if not history:
        return UNCONFIGURED, None
    return await propose(store, message, alias, repo, history, arg.lower(), settings)


async def decide(settings, store, message, token, confirm):
    row = await rollback_runs.pending(store, message, token)
    if not row:
        return UNAVAILABLE
    if not confirm:
        return "Rollback cancelled." if await rollback_runs.claim(store, token, "cancelled") else UNAVAILABLE
    catalog = await asyncio.to_thread(load_catalog, settings, fresh=True)
    valid = project_url(catalog.get(row.alias, {})) == row.url
    if valid and uses_tags(Repository.parse(row.url), catalog[row.alias]):
        await rollback_runs.claim(store, token, "stale")
        return no_rollback(row.alias)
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
                command = "rel" if action == "p" else "rollback"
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
