"""Telegram release browsing and confirmation in the configured forum."""

import asyncio
import json
import logging
import re
from asyncio import sleep
from hashlib import sha256
from secrets import token_hex

from aiogram.types import InlineKeyboardButton as Button
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy.exc import OperationalError

from . import rebases, release_controls, release_progress, release_versioning, rollback_runs
from .catalog import CatalogUnavailable, load_catalog, project_url
from .commands import available_aliases, utc_timestamp
from .deployments import Deployments, FIRST_PROXY, current
from .git_providers import GitHub
from .git_urls import Repository
from .interfaces import Blocked, Failure, ProviderError
from .revision_labels import display_commits, label, labels, short, verified_tags

UNCONFIGURED = "Deployment is not configured"
UNAVAILABLE = "This rollback is unavailable or already handled."
PAGE_SIZE = 5
WATCH_INTERVAL = 10
log = logging.getLogger(__name__)


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows).model_dump_json(exclude_none=True) if rows else None


def project_key(alias, url, environment="staging"):
    if environment != "staging":
        url += "#" + environment
    return sha256(f"{alias}\0{url}".encode()).hexdigest()[:16]


def describe(release, active, revision=None):
    when = utc_timestamp(release.date)
    icon = {"success": "✅", "failure": "❌", "error": "❌"}.get(release.state, "⏳")
    suffix = ""
    if release == active:
        icon, suffix = "🟢", " · Current"
    return f"{icon} {revision or short(release.sha)} · {when}{suffix}"


def uses_tags(repo, entry):
    policy = release_versioning.resolve(repo, entry)
    return bool(policy and getattr(release_versioning.handler(repo, policy), "completion", "staging") == "tag")


def empty_history(environment):
    if environment == "staging":
        return UNCONFIGURED
    return f"{environment} · No deployments yet."


def no_rollback(alias):
    return f"{alias} uses Git tag releases.\nRollback is unavailable for this project."


def without_commit_ids(text):
    return re.sub(r"(?i)(?<!\w)[0-9a-f]{7,40}(?!\w)", "[commit]", text)


async def environment_summary(alias, repo, name, settings, *, compact):
    try:
        history = await Deployments(repo, settings).for_environment(name).history(limit=1)
        active = current(history)
        if not active:
            line = "No successful deployments" if history else "No deployments yet."
        elif compact:
            tags = await verified_tags(settings, repo, {active.sha})
            line = f"{tags.get(active.sha, 'Untagged deployment')} · {utc_timestamp(active.date)}"
        else:
            line = describe(active, active, await label(settings, repo, active.sha))
    except (ProviderError, Blocked, ValueError) as exc:
        line = without_commit_ids(str(exc)) if compact else str(exc)
    except (OSError, TimeoutError):
        line = "Deployment history unavailable"
    return f"{alias} · {name} · {line}"


async def overview(alias, entry, settings, operations):
    operation = ""
    try:
        repo = Repository.parse(project_url(entry))
        operation = operations.get((alias, repo), "")
        if uses_tags(repo, entry):
            entries, _ = await GitHub(repo, settings).tag_history(limit=1)
            latest = f"{entries[0].tag} · {utc_timestamp(entries[0].date)}" if entries else "No stable releases"
            status = f"{alias} · Git tags · {latest}"
        else:
            status = "\n".join([await environment_summary(alias, repo, name, settings, compact=True)
                                for name in release_versioning.environments(repo, entry)])
    except ValueError:
        status = f"{alias} · {UNCONFIGURED}"
    except (ProviderError, Blocked) as exc:
        status = f"{alias} · {without_commit_ids(str(exc))}"
    except (OSError, TimeoutError):
        status = f"{alias} · Release history unavailable"
    return status + (f"\n{without_commit_ids(operation)}" if operation else "")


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
                     f"{' · Latest' if latest else ''}\n   {utc_timestamp(entry.date)}")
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


async def page(alias, repo, history, number, settings=None, *, environment="staging", on_label_error=None):
    active = current(history)
    key = project_key(alias, repo.url, environment)
    end = number * PAGE_SIZE
    entries = history[end - PAGE_SIZE:end]
    if not entries:
        return "No releases on this page.", None
    revisions = await labels(settings, repo, (entry.sha for entry in entries), on_unavailable=on_label_error)
    prefixes = page_labels(entries)
    lines = [f"{alias} · {environment} · UTC · Page {number}"]
    if repo == release_versioning.PROXY and not active:
        lines.append(FIRST_PROXY)
    buttons = []
    for entry in entries:
        title = entry.title.splitlines()[0][:110] if entry.title else ""
        if entry.state in ("failure", "error"):
            title = "Deployment failed"
        elif entry.state == "incompatible":
            title = "Incompatible deployment. Rollback unavailable."
        revision = revisions[entry.sha]
        prefix = short(entry.sha)
        revision = (prefixes[entry.sha] if revision == prefix else
                    revision.removesuffix(f" ({prefix})") + f" ({prefixes[entry.sha]})")
        lines.append(describe(entry, active, revision) + (f"\n   {title}" if title else ""))
    actions = []
    if rollback_targets(key, active, entries):
        actions.append(Button(text="Rollback", callback_data=f"rel:r:{key}:{number}:{page_key(history, entries)}"))
    buttons.extend(navigation(key, number, len(history) > end, actions))
    return "\n\n".join(lines), keyboard(buttons)


def history_keyboard(markup, key, number, *, watching=False, view=None, cancel=None):
    view = view or token_hex(6)
    rows = json.loads(markup)["inline_keyboard"] if markup else [
        [button.model_dump(exclude_none=True) for button in row] for row in navigation(key, number, False)
    ]
    for row in rows:
        for button in row:
            data = button.get("callback_data", "")
            if data.startswith("rel:p:"):
                button["callback_data"] = ":".join(data.split(":")[:4]) + f":{view}"
            if data.startswith("rel:r:"):
                button["callback_data"] = f"{data}:{view}"
            if cancel and data.startswith("rel:h:"):
                button["callback_data"] = cancel
    rows[-1].insert(0, {"text": f"Watch: {'On' if watching else 'Off'}",
                        "callback_data": f"rel:w:{key}:{number}:{int(watching)}:{view}"})
    return json.dumps({"inline_keyboard": rows})


async def history_page(settings, store, message, alias, repo, entry, number, *, on_label_error=None):
    if uses_tags(repo, entry):
        text, markup = await tag_page(alias, repo, number, settings)
    else:
        name = entry.get("_environment", "staging")
        api = Deployments(repo, settings).for_environment(name)
        history = await api.history(limit=number * PAGE_SIZE + 1)
        text, markup = (await page(alias, repo, history, number, settings, environment=name, on_label_error=on_label_error)
                        if history else (FIRST_PROXY if repo == release_versioning.PROXY else empty_history(name), None))
    if not markup:
        text = f"{alias} · UTC · Page {number}\n\n{text}"
    operation = (await release_progress.operations(store, message)).get((alias, repo))
    return display_commits(f"{text}\n\n{operation}" if operation else text), markup


async def reveal(settings, store, message, data, saved):
    _, _, key, number, expected, *_ = data.split(":")
    project = await history_project(settings, store, message, key)
    if not project:
        return RESTRICTED
    alias, repo, entry = project
    if uses_tags(repo, entry):
        return no_rollback(alias)
    end = int(number) * PAGE_SIZE
    history = await Deployments(repo, settings).for_environment(entry["_environment"]).history(limit=end + 1)
    entries = history[end - PAGE_SIZE:end]
    if page_key(history, entries) != expected:
        return "Release history changed. Reopen the project history."
    targets = rollback_targets(token_hex(8) if release_controls.history_control(saved.markup) else key,
                               current(history), entries)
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
            UPDATE release_messages SET markup=?,revision=revision+1,edit_at=COALESCE(edit_at,0)
            WHERE chat_id=? AND message_id=?
        """, (markup, message.chat_id, saved.message_id))
    return None


async def propose(store, message, alias, repo, history, prefix, settings=None, *, source=None, environment="staging"):
    active = current(history)
    if not active:
        return (FIRST_PROXY if repo == release_versioning.PROXY else "No successful deployments."), None
    targets = {item.sha for item in history if item.state == "success" and item.sha != active.sha
               and item.sha.startswith(prefix)}
    if prefix and (len(targets) > 1 or (targets and active.sha.startswith(prefix))):
        return "Ambiguous commit. Use a longer SHA.", None
    if not targets:
        if repo == release_versioning.PROXY:
            return "No compatible previous staging success for this SHA. Check master and the deploy protocol.", None
        return "No matching successful release with a different SHA.", None
    target = next(item.sha for item in history if item.sha in targets)
    token = await rollback_runs.propose(store, message, alias, repo, active, history[0], target, source=source, environment=environment)
    if not token:
        return "A release or rollback is active or unresolved for this service.", None
    revisions = await labels(settings, repo, (active.sha, target))
    text = (f"⚠️ Confirm rollback\n\nProject: {alias}\nEnvironment: {environment}\n\n"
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


async def history_project(settings, store, message, key):
    if message.access_denial_reason(settings.chat_id, settings.allowed_user_ids, allow_general=True):
        return None
    catalog = await asyncio.to_thread(load_catalog, settings)
    allowed, _ = await scope(store, message, catalog)
    for alias in available_aliases(allowed):
        url = project_url(allowed[alias])
        try:
            repo = Repository.parse(url)
            release_versioning.check_proxy(alias, repo, allowed[alias])
            names = release_versioning.environments(repo, allowed[alias])
        except (Blocked, ValueError):
            continue
        for name in names:
            if project_key(alias, url, name) == key:
                return alias, repo, dict(allowed[alias], _environment=name)
    return None


async def current_view(conn, chat_id, message_id):
    return (await conn.exec_driver_sql("""
        SELECT * FROM release_messages r WHERE chat_id=? AND message_id=?
        AND close_update IS NULL AND NOT history_unavailable
        AND NOT EXISTS (SELECT 1 FROM missing_topics WHERE chat_id=r.chat_id AND thread_id=r.thread_id)
    """, (chat_id, message_id))).first()


async def update_view(conn, row, text, markup, rendered):
    await conn.exec_driver_sql("""
        UPDATE release_messages SET history_text=?,markup=?,history_render=?,revision=revision+1,loading_control=NULL,
            edit_at=CASE WHEN edit_at>0 THEN edit_at ELSE 0 END WHERE chat_id=? AND message_id=?
    """, (text, markup, rendered, row.chat_id, row.message_id))


def watch_keyboard(markup, watching):
    rows = json.loads(markup)
    for row in rows["inline_keyboard"]:
        for button in row:
            data = button.get("callback_data", "")
            if data.startswith("rel:w:"):
                parts = data.split(":")
                parts[4] = str(int(watching))
                button.update(text=f"Watch: {'On' if watching else 'Off'}", callback_data=":".join(parts))
    return json.dumps(rows)


def stop_watch(store, chat, mid):
    store.history_watches.pop((chat, mid), None)


async def stop_watches(store):
    store.history_watches.clear()
    tasks = list(store.history_watch_tasks | store.history_load_tasks)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def reconcile_watch(bot, store, source):
    coordinates = (source.chat_id, source.message_id)
    control = release_controls.history_control(source.markup)
    if not control or control.split(":")[4] != "1" or coordinates in store.history_watches:
        return source
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        row = await current_view(conn, *coordinates)
        if not row or row.loading_control or row.revision != source.revision or coordinates in store.history_watches:
            return None
        await update_view(conn, row, row.history_text, watch_keyboard(row.markup, False), row.history_render)
        row = await current_view(conn, *coordinates)
    await release_controls.edit(bot, store, *coordinates)
    return row


NAVIGATION_TIMEOUT = 30


def start_navigation(bot, settings, store, message, source, data):
    task = asyncio.create_task(navigate(bot, settings, store, message, source, data))
    store.history_load_tasks.add(task)
    task.add_done_callback(store.history_load_tasks.discard)


async def navigate(bot, settings, store, message, source, data):
    coordinates = source.chat_id, source.message_id
    _, _, key, *args = data.split(":")
    error = None
    try:
        async with asyncio.timeout(NAVIGATION_TIMEOUT):
            await release_controls.edit(bot, store, *coordinates)
            async with store.engine.connect() as conn:
                row = await current_view(conn, *coordinates)
                if not row or row.revision != source.revision:
                    return
            if not args or not re.fullmatch(r"[1-9][0-9]{0,6}", args[0]):
                raise ValueError
            number = int(args[0])
            project = await history_project(settings, store, message, key)
            if not project:
                error = RESTRICTED
            else:
                text, rendered_markup = await history_page(settings, store, message, *project, number)
    except CatalogUnavailable:
        error = "The project catalog is temporarily unavailable."
    except (ProviderError, Blocked) as exc:
        error = str(exc)
    except ValueError:
        error = UNCONFIGURED
    except TimeoutError:
        error = "Release history took too long to load. Try again."
    except Exception:
        log.exception("Project history navigation failed")
        error = "Release history could not be loaded. Try again."
    while True:
        try:
            if error is not None:
                changed = await finish_navigation(store, message, source, data, error=error)
            else:
                changed = await finish_navigation(store, message, source, data, page=(key, number, text, rendered_markup))
            break
        except OperationalError:
            log.warning("SQLite temporarily unavailable while completing history navigation")
            await asyncio.sleep(1)
    if changed:
        await release_controls.edit(bot, store, *coordinates)


async def finish_navigation(store, message, source, data, *, error=None, page=None):
    coordinates = source.chat_id, source.message_id
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        row = await current_view(conn, *coordinates)
        if not row or row.revision != source.revision or row.loading_control != data:
            return False
        if error is not None:
            if error == RESTRICTED:
                stop_watch(store, *coordinates)
            markup = watch_keyboard(row.markup, coordinates in store.history_watches)
            await update_view(conn, row, row.history_text, markup, row.history_render)
            await conn.exec_driver_sql("UPDATE processed_updates SET reply=?,next_attempt_at=0 WHERE update_id=?",
                                       (error, message.update_id))
        else:
            key, number, text, rendered_markup = page
            cancel = next((value for value in release_controls.callbacks(row.markup)
                           if (value or "").startswith("rel:h:")), None)
            markup = history_keyboard(rendered_markup, key, number, watching=coordinates in store.history_watches,
                                      cancel=cancel)
            await update_view(conn, row, text, markup, release_controls.history_render(text, markup))
    return True


async def history_click(bot, settings, store, message, source, data):
    _, action, key, *args = data.split(":")
    coordinates = (source.chat_id, source.message_id)
    try:
        if action == "w" and len(args) == 3:
            enabling = args[1] == "0" and coordinates not in store.history_watches
            if enabling and not await history_project(settings, store, message, key):
                return RESTRICTED
            session = object()
            async with store.engine.begin() as conn:
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
                row = await current_view(conn, *coordinates)
                if not row or row.loading_control or row.revision != source.revision or data not in release_controls.callbacks(row.markup):
                    return None
                if not await store.save_topic_update(conn, message):
                    return None
                await update_view(conn, row, row.history_text, watch_keyboard(row.markup, enabling), row.history_render)
                if enabling:
                    store.history_watches[coordinates] = session
                else:
                    stop_watch(store, *coordinates)
            if enabling:
                previous = store.history_watch_workers.get(coordinates)
                task = asyncio.create_task(watch(bot, settings, store, message, coordinates, session, previous))
                store.history_watch_workers[coordinates] = task
                store.history_watch_tasks.add(task)
                task.add_done_callback(store.history_watch_tasks.discard)
        elif (action == "t" and len(args) == 1) or (action == "q" and not args):
            control = release_controls.history_control(source.markup)
            if control:
                key = control.split(":")[2]
            project = await history_project(settings, store, message, key)
            if not project:
                return RESTRICTED
            alias, repo, entry = project
            if uses_tags(repo, entry):
                return no_rollback(alias)
            name = entry["_environment"]
            prefix = args[0].lower() if args else ""
            history = await Deployments(repo, settings).for_environment(name).history(prefix=prefix)
            text, markup = (await propose(store, message, alias, repo, history, prefix, settings,
                                          source=source, environment=name)
                            if history else (FIRST_PROXY if repo == release_versioning.PROXY else empty_history(name), None))
            await store.queue_reply(message, text, markup=markup)
            return None
        else:
            return UNAVAILABLE
        await release_controls.edit(bot, store, *coordinates)
        return None
    except CatalogUnavailable:
        return "The project catalog is temporarily unavailable."
    except (ProviderError, Blocked) as exc:
        return str(exc)
    except ValueError:
        return UNCONFIGURED


async def watch(bot, settings, store, message, coordinates, session, previous=None):
    delay = WATCH_INTERVAL
    try:
        while store.history_watches.get(coordinates) is session:
            await sleep(delay)
            if previous:
                await asyncio.shield(previous)
                previous = None
            if store.history_watches.get(coordinates) is not session:
                break
            async with store.engine.connect() as conn:
                row = await current_view(conn, *coordinates)
            control = release_controls.history_control(row.markup) if row else None
            if not control:
                break
            if row.loading_control:
                continue
            if row.edit_at is not None:
                await release_controls.edit(bot, store, *coordinates)
                continue
            _, _, key, number, _, view = control.split(":")
            label_errors = []
            try:
                project = await history_project(settings, store, message, key)
                if not project:
                    break
                if store.history_watches.get(coordinates) is not session:
                    break
                text, markup = await history_page(settings, store, message, *project, int(number),
                                                  on_label_error=label_errors.append)
            except ProviderError as exc:
                if exc.kind in (Failure.CREDENTIALS, Failure.DENIED) and not exc.retry_after:
                    break
                delay = max(min(delay * 2, 300), exc.retry_after or 0)
                continue
            except (CatalogUnavailable, TimeoutError, OSError):
                delay = min(delay * 2, 300)
                continue
            except (Blocked, ValueError):
                break
            for exc in label_errors:
                if isinstance(exc, ProviderError) and (exc.retry_after or exc.kind in (Failure.THROTTLED, Failure.TRANSPORT)):
                    delay = max(min(delay * 2, 300), exc.retry_after or 0)
                    break
                if isinstance(exc, (TimeoutError, OSError)):
                    delay = min(delay * 2, 300)
                    break
            else:
                delay = WATCH_INTERVAL
            cancel = next(data for data in release_controls.callbacks(row.markup) if (data or "").startswith("rel:h:"))
            markup = history_keyboard(markup, key, int(number), watching=True, view=view, cancel=cancel)
            rendered = release_controls.history_render(text, markup)
            if rendered == row.history_render:
                continue
            async with store.engine.begin() as conn:
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
                fresh = await current_view(conn, *coordinates)
                if (not fresh or fresh.revision != row.revision
                        or store.history_watches.get(coordinates) is not session):
                    continue
                await update_view(conn, fresh, text, markup, rendered)
            await release_controls.edit(bot, store, *coordinates)
    except Exception:
        log.exception("Release history Watch stopped unexpectedly")
    finally:
        if store.history_watches.get(coordinates) is session:
            stop_watch(store, *coordinates)
        if store.history_watch_workers.get(coordinates) is asyncio.current_task():
            store.history_watch_workers.pop(coordinates, None)


async def browse(settings, store, message, catalog, command, args):
    if command == "rel":
        available, missing = await scope(store, message, catalog)
        if available is not catalog and args and args[0] not in available:
            return RESTRICTED, None
        catalog = available
    if command == "rel" and not args:
        operations = await release_progress.operations(store, message)
        lines = await asyncio.gather(*(overview(alias, catalog[alias], settings, operations)
                                       for alias in available_aliases(catalog)))
        return "\n\n".join(["📦 Latest releases · UTC", *lines, *missing]), None
    name = "staging"
    if args and (url := project_url(catalog.get(args[0], {}))):
        alias = args[0]
        repo = Repository.parse(url)
        release_versioning.check_proxy(alias, repo, catalog[alias])
        names = release_versioning.environments(repo, catalog[alias])
        if names != ("staging",):
            if len(args) == 1:
                text = f"Rollback · {alias}"
                if command == "rel":
                    text = "\n".join([await environment_summary(alias, repo, env, settings, compact=False) for env in names])
                    operation = (await release_progress.operations(store, message)).get((alias, repo))
                    if operation:
                        text += f"\n{operation}"
                rows = []
                for env in names:
                    key = project_key(alias, repo.url, env)
                    data = f"rel:p:{key}:1" if command == "rel" else f"rel:q:{key}"
                    rows.append([Button(text=env, callback_data=data)])
                return text + "\n\nSelect environment", keyboard(rows + navigation("", 1, False))
            name = args[1]
            if name not in names:
                return "Select an active environment: " + ", ".join(names), None
            args = [alias, *args[2:]]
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
    if command == "rel":
        text, markup = await history_page(settings, store, message, alias, repo, dict(catalog[alias], _environment=name), number)
        return text, history_keyboard(markup, project_key(alias, repo.url, name), number)
    if uses_tags(repo, catalog[alias]):
        return no_rollback(alias), None
    history = await Deployments(repo, settings).for_environment(name).history(prefix=arg.lower())
    if not history:
        return (FIRST_PROXY if repo == release_versioning.PROXY else empty_history(name)), None
    return await propose(store, message, alias, repo, history, arg.lower(), settings, environment=name)


async def cancel_rollback(store, message, data, message_id):
    token = data.removeprefix("rel:n:")
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        saved = (await conn.exec_driver_sql("""
            SELECT markup FROM release_messages WHERE chat_id=? AND thread_id=? AND message_id=? AND close_update IS NULL
        """, (message.chat_id, message.thread_id, message_id))).first()
        if not saved or data not in release_controls.callbacks(saved.markup):
            return False
        changed = await conn.exec_driver_sql("""
            UPDATE rollbacks SET state='cancelled'
            WHERE token=? AND chat_id=? AND thread_id=? AND user_id=? AND state='pending'
        """, (token, message.chat_id, message.thread_id, message.user_id))
        if not changed.rowcount:
            return False
        await conn.exec_driver_sql("""
            UPDATE release_messages SET close_update=?,edit_at=COALESCE(edit_at,0),revision=revision+1
            WHERE chat_id=? AND message_id=?
        """, (message.update_id, message.chat_id, message_id))
        return True


async def decide(settings, store, message, token):
    row = await rollback_runs.pending(store, message, token)
    if not row:
        return UNAVAILABLE
    catalog = await asyncio.to_thread(load_catalog, settings, fresh=True)
    valid = project_url(catalog.get(row.alias, {})) == row.url
    if valid and uses_tags(Repository.parse(row.url), catalog[row.alias]):
        await rollback_runs.claim(store, token, "stale")
        return no_rollback(row.alias)
    if valid:
        revision = await label(settings, row.url, row.target)
        repo = Repository.parse(row.url)
        release_versioning.check_proxy(row.alias, repo, catalog[row.alias])
        if row.environment not in release_versioning.environments(repo, catalog[row.alias]):
            await rollback_runs.claim(store, token, "stale")
            return "Deployment environments changed. Request a new rollback."
        api = Deployments(repo, settings).for_environment(row.environment)
        history = await api.history(prefix=row.target)
        active = current(history)
        valid = (active and active.id == row.current_id and active.sha == row.current_sha
                 and history[0].id == row.latest_id and history[0].state == row.latest_state
                 and any(r.sha == row.target and r.state == "success" for r in history))
    if not valid:
        await rollback_runs.claim(store, token, "stale")
        return "Release history changed. Request a new rollback."
    if row.environment != "staging" or repo == release_versioning.PROXY:
        baseline = await api.preflight(row.target)
        if (baseline["latest"] != row.latest_id or baseline["current"] != row.current_id
                or repo == release_versioning.PROXY and (baseline["sha"] != row.current_sha
                                                        or baseline["state"] != row.latest_state)):
            await rollback_runs.claim(store, token, "stale")
            return "Release history changed. Request a new rollback."
    if not await rollback_runs.claim(store, token, "dispatching"):
        return UNAVAILABLE
    try:
        options = {"branch": "master"} if row.environment != "staging" or repo == release_versioning.PROXY else {}
        run = await api.dispatch(row.target, **options)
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
        if action == "y" and len(args) == 1:
            return await decide(settings, store, message, args[0])
        return UNAVAILABLE
    except Blocked as exc:
        return str(exc)
    except CatalogUnavailable:
        return "The project catalog is temporarily unavailable."
    except ProviderError as exc:
        return str(exc)
