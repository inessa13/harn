import asyncio
import json
import logging
import sqlite3
import subprocess
import threading
from unittest.mock import patch

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from sqlalchemy.exc import IntegrityError

from harn import git_transport, preparation, workspace
from harn.catalog import load_catalog
from harn.preparation import prepare_one, project_settings
from harn.storage import ExecutionFailure
from harn.telegram import deliver_one
from harn.workspace import WorkspaceError, repository_identity
from tests.fixtures import CATALOG, GIT_URLS, event
from tests.fixtures import handle_draft_update as handle_update


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def commit(repo, name):
    (repo / name).write_text(name)
    git(repo, "add", name)
    git(repo, "-c", "user.name=Tests", "-c", "user.email=test@example.org", "commit", "-qm", name)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def projects(tmp_path, settings, monkeypatch):
    settings.workspace_root = tmp_path / "workspaces"
    entries = {}
    git_config = tmp_path / "gitconfig"
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(git_config))
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    for alias in ("api", "ui"):
        url = CATALOG[alias]["url"]
        remote = tmp_path / alias
        remote.mkdir()
        git(remote, "init", "-q", "-b", "trunk")
        commit(remote, "initial")
        git(remote, "config", "--global", f"url.{remote.as_uri()}.insteadOf", GIT_URLS[alias])
        entries[alias] = dict(url=url, verification_image="python:3.12", verification_command="exit 17")
    git(tmp_path / "api", "checkout", "-qb", "develop")
    commit(tmp_path / "api", "development")
    entries["api"]["target_branch"] = "develop"
    monkeypatch.setattr(preparation, "load_catalog", lambda _: entries)
    monkeypatch.setattr("harn.telegram.load_catalog", lambda _: entries)
    return entries


def state(db_path):
    with sqlite3.connect(db_path) as db:
        return db.execute("SELECT id, state, preparation_attempt FROM tasks ORDER BY id").fetchall()


@pytest.fixture
def publish_catalog(projects, tmp_path, monkeypatch, settings):
    """Serve the Bitbucket meta-repository from a local Git remote."""
    remote = tmp_path / "meta"
    remote.mkdir()
    settings.meta_repo_url = "https://bitbucket.org/example/meta"
    settings.meta_repo_branch = "catalog"
    git(remote, "init", "-q", "-b", "main")
    commit(remote, "initial")
    git(remote, "checkout", "-qb", settings.meta_repo_branch)
    git(remote, "config", "--global", f"url.{remote.as_uri()}.insteadOf", "git@ssh.bitbucket.org:example/meta.git")
    monkeypatch.setattr(preparation, "load_catalog", load_catalog)
    monkeypatch.setattr("harn.telegram.load_catalog", load_catalog)

    def publish():
        lines = []
        for alias, fields in projects.items():
            lines.append(f"[projects.{alias}]")
            lines.extend(f"{key} = {json.dumps(value)}" for key, value in fields.items())
        (remote / "projects.toml").write_text("\n".join(lines))
        git(remote, "add", "projects.toml")
        git(remote, "-c", "user.name=Tests", "-c", "user.email=test@example.org", "commit", "-qm", "catalog")

    return publish


def listed_changes(root):
    listing = json.loads(subprocess.check_output(["openspec", "list", "--json"], cwd=root))
    assert listing["root"]["path"] == str(root.resolve())
    return [change["name"] for change in listing["changes"]]


@pytest.mark.parametrize("field", ["verification_image", "verification_command"])
@pytest.mark.parametrize("invalid", [None, "  ", 4])
def test_verification_settings(field, invalid):
    entry = dict(url=CATALOG["api"]["url"], verification_image="python", verification_command="pytest")
    if invalid is None:
        del entry[field]
    else:
        entry[field] = invalid
    with pytest.raises(WorkspaceError, match=field):
        project_settings({"api": entry}, "api", entry["url"])


@pytest.mark.parametrize("url", [None, CATALOG["ui"]["url"]])
def test_catalog_identity_must_match(url):
    with pytest.raises(WorkspaceError, match="Restore the registered"):
        project_settings({"api": {"url": url}} if url else {}, "api", CATALOG["api"]["url"])


def test_common_clone_addresses_share_provider_identity():
    identity = repository_identity("https://github.com/example/api")
    assert repository_identity("git@github.com:example/api.git") == identity
    assert repository_identity("ssh://git@github.com/example/api.git") == identity
    with pytest.raises(WorkspaceError, match="credential-free"):
        repository_identity("https://token@github.com/example/api")


@pytest.mark.asyncio
@pytest.mark.parametrize("blank", [False, True])
async def test_preparation_and_restart(settings, store, db_path, tmp_path, monkeypatch, open_store, projects, blank):
    if blank:
        projects["ui"]["target_branch"] = "  "
    await handle_update(event(10, "repos: api, ui\nFirst"), settings, store)
    root = settings.workspace_root / "1"
    clone = preparation.prepare_checkout
    cloning = threading.Event()
    registered = threading.Event()

    def interrupted(root, alias, base, branch, settings):
        assert state(db_path)[0] == (1, "PREPARING", 1)
        with sqlite3.connect(db_path) as db:
            assert db.execute("SELECT branch, sha FROM project_bases WHERE alias=?", (alias,)).fetchone() == (
                base.branch, base.sha,
            )
        if alias == "ui":
            # Simulate a process exit after Git has created its destination.
            partial = root / ".harn-staging/repos" / alias
            partial.mkdir()
            (partial / "partial-pack").touch()
            cloning.set()
            assert registered.wait(5)
            raise asyncio.CancelledError
        clone(root, alias, base, branch, settings)

    with patch.object(preparation, "prepare_checkout", interrupted):
        worker = asyncio.create_task(prepare_one(settings, store))
        assert await asyncio.to_thread(cloning.wait, 5)
        try:
            await handle_update(event(20, "repos: api\nSecond", thread_id=11), settings, store)
            assert state(db_path) == [(1, "PREPARING", 1), (2, "NEW", 0)]
        finally:
            registered.set()
        with pytest.raises(asyncio.CancelledError):
            await worker
    bases = await store.project_bases(1)
    assert bases["api"].branch == "develop" and bases["ui"].branch == "trunk"
    assert bases["api"].verification_command == "exit 17"
    for alias, base in bases.items():
        assert base.sha == git(tmp_path / alias, "rev-parse", "HEAD")
        commit(tmp_path / alias, "later")
    await store.engine.dispose()
    store = await open_store()
    assert await prepare_one(settings, store)
    assert state(db_path) == [(1, "SPEC_DRAFTING", 1), (2, "NEW", 0)]
    assert (root / ".codex").is_dir()
    assert listed_changes(root) == ["task-1"]
    for alias, base in bases.items():
        repo = root / "repos" / alias
        assert git(repo, "rev-parse", "HEAD") == base.sha
        assert git(repo, "symbolic-ref", "--short", "HEAD") == "ai/task-1"
        assert git(repo, "status", "--porcelain") == ""
        assert base.url == projects[alias]["url"]
        assert git(repo, "config", "remote.origin.url") == GIT_URLS[alias]
        assert git(tmp_path / alias, "branch", "--list", "ai/*") == ""
    assert not list((root / ".harn-staging/repos").iterdir())
    assert await prepare_one(settings, store)
    assert not await prepare_one(settings, store)
    assert state(db_path) == [(1, "SPEC_DRAFTING", 1), (2, "SPEC_DRAFTING", 1)]


@pytest.mark.asyncio
async def test_retry_refreshes_existing_checkouts(settings, store, open_store, projects, tmp_path, publish_catalog):
    publish_catalog()
    await handle_update(event(1, "repos: api, ui\nRefresh both projects"), settings, store)
    with patch.object(preparation, "ensure_scaffold", side_effect=WorkspaceError("Conflicting scaffold")):
        await prepare_one(settings, store)
    assert (await store.task(-42, 10)).state == "FAILED"
    saved = await store.project_bases(1)
    # A checkout created before the SSH hostname migration still matches the updated catalog.
    git(settings.workspace_root / "1/repos/ui", "remote", "set-url", "origin", "git@bitbucket.org:example/ui.git")
    projects["ui"]["url"] = GIT_URLS["ui"]
    for alias, entry in projects.items():
        entry.update(target_branch="another-branch", verification_image=f"{alias}:2", verification_command="test")
        commit(tmp_path / alias, "later")
    publish_catalog()
    await handle_update(event(2, "/retry"), settings, store)
    await store.engine.dispose()
    store = await open_store()

    checkout = preparation.prepare_checkout

    def advance_catalog(root, alias, base, branch, settings):
        checkout(root, alias, base, branch, settings)
        if alias == "api":
            projects["ui"]["verification_command"] = "newer command"
            publish_catalog()

    with patch.object(preparation, "prepare_checkout", advance_catalog), patch.object(
        preparation, "load_catalog", wraps=load_catalog
    ) as refresh:
        await prepare_one(settings, store)
    refresh.assert_called_once_with(settings)
    assert (await store.task(-42, 10)).state == "SPEC_DRAFTING"
    bases = await store.project_bases(1)
    for alias in projects:
        assert (bases[alias].branch, bases[alias].sha) == (saved[alias].branch, saved[alias].sha)
        assert git(settings.workspace_root / "1/repos" / alias, "rev-parse", "HEAD") == saved[alias].sha
        assert (bases[alias].verification_image, bases[alias].verification_command) == (f"{alias}:2", "test")


@pytest.mark.asyncio
@pytest.mark.parametrize(("change", "reason"), [
    ("remove", "registered alias"), ("url", "registered repository URL"), ("verification_command", "nonblank"),
])
async def test_retry_revalidates_existing_checkout(change, reason, settings, store, projects):
    await handle_update(event(1), settings, store)
    with patch.object(preparation, "ensure_scaffold", side_effect=WorkspaceError("Conflicting scaffold")):
        await prepare_one(settings, store)
    assert (settings.workspace_root / "1/repos/api/.git").is_dir()
    if change == "remove":
        del projects["api"]
    elif change == "url":
        projects["api"]["url"] = projects["ui"]["url"]
    else:
        projects["api"][change] = " "
    await handle_update(event(2, "/retry"), settings, store)
    await prepare_one(settings, store)
    task = await store.task(-42, 10)
    assert task.state == "FAILED" and task.failure.project == "api" and reason in task.failure.reason


@pytest.mark.asyncio
async def test_retry_fetches_saved_bitbucket_commit_over_ssh(settings, store, projects, tmp_path):
    await handle_update(event(1, "repos: ui\nPrepare UI"), settings, store)
    with patch.object(preparation, "prepare_checkout", side_effect=WorkspaceError("Clone unavailable.")):
        await prepare_one(settings, store)
    task = await store.task(-42, 10)
    saved = (await store.project_bases(task.id))["ui"]
    assert task.state == "FAILED" and task.projects["ui"] == saved.url == CATALOG["ui"]["url"]

    # The next clone cannot include the pinned SHA through an advertised branch.
    remote = tmp_path / "ui"
    git(remote, "checkout", "--orphan", "replacement")
    commit(remote, "replacement")
    git(remote, "branch", "-D", saved.branch)
    git(remote, "config", "uploadpack.allowAnySHA1InWant", "true")

    await handle_update(event(2, "/retry"), settings, store)
    await prepare_one(settings, store)
    assert (await store.task(-42, 10)).state == "SPEC_DRAFTING"
    assert (await store.project_bases(task.id))["ui"] == saved
    repo = settings.workspace_root / str(task.id) / "repos/ui"
    assert git(repo, "rev-parse", "HEAD") == saved.sha
    assert git(repo, "config", "remote.origin.url") == GIT_URLS["ui"]


@pytest.mark.asyncio
async def test_pinned_commit_unavailable(settings, store, projects, tmp_path):
    await handle_update(event(1), settings, store)
    sha = git(tmp_path / "api", "rev-parse", "HEAD")
    with patch.object(preparation, "prepare_checkout", side_effect=asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            await prepare_one(settings, store)
    remote = tmp_path / "api"
    git(remote, "reset", "--hard", "trunk")
    git(remote, "reflog", "expire", "--expire=now", "--all")
    git(remote, "gc", "--prune=now")
    await prepare_one(settings, store)
    task = await store.task(-42, 10)
    assert task.state == "FAILED" and task.failure.project == "api"
    assert sha[:7] in task.failure.reason and sha not in task.failure.reason
    assert (await store.project_bases(1))["api"].sha == sha


@pytest.mark.asyncio
async def test_missing_target_branch(settings, store, projects):
    projects["api"]["target_branch"] = "devel*"
    await handle_update(event(1), settings, store)
    await prepare_one(settings, store)
    assert "Invalid target branch" in (await store.task(-42, 10)).failure.reason
    projects["api"]["target_branch"] = "absent"
    await handle_update(event(2, "/retry"), settings, store)
    await prepare_one(settings, store)
    reason = (await store.task(-42, 10)).failure.reason
    assert f"git ls-remote (HTTPS) {GIT_URLS['api']} refs/heads/absent" in reason
    assert "'absent' does not exist" in reason
    assert await store.project_bases(1) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(("stderr", "cause"), [
    ("Permission denied (publickey).", "SSH authentication failed. Check the SSH identity used by the service."),
    ("Host key verification failed.", "SSH host key verification failed. Check the service's trusted host keys."),
    ("The requested repository either does not exist or you do not have access.",
     "Check the project path and read access for the service's SSH identity."),
    ("Connection timed out", "The remote lookup timed out."),
    ("Unrecognized service response", "Git exited with code 128. The cause of the lookup failure could not be determined."),
])
async def test_bitbucket_project_lookup_diagnostic(
    stderr, cause, settings, store, db_path, projects, publish_catalog, monkeypatch, tmp_path, bot, caplog,
):
    publish_catalog()
    marker = "fixture-only-credential"
    # Run Git's SSH transport against a local stand-in for Bitbucket.
    for directory in ("meta", "ui"):
        git(tmp_path, "config", "--global", "--unset", f"url.{(tmp_path / directory).as_uri()}.insteadOf")
    ssh = tmp_path / "ssh"
    ssh.write_text("""#!/bin/sh
case "$*" in
    *"git@ssh.bitbucket.org git-upload-pack 'example/meta.git'") exec git-upload-pack "$TEST_META_REPO" ;;
    *"git@ssh.bitbucket.org git-upload-pack 'example/ui.git'") echo "$TEST_SSH_ERROR" >&2; exit 1 ;;
    *) exit 2 ;;
esac
""")
    ssh.chmod(0o755)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "ssh")
    monkeypatch.setenv("GIT_SSH_COMMAND", str(ssh))
    monkeypatch.setenv("GIT_SSH_VARIANT", "ssh")
    monkeypatch.setenv("TEST_META_REPO", str(tmp_path / "meta"))
    monkeypatch.setenv("TEST_SSH_ERROR", f"{stderr}\n{marker}")
    await handle_update(event(1, "repos: ui\nPrepare UI"), settings, store)
    assert await deliver_one(bot, store)
    assert bot.send_message.await_args.kwargs["text"] == "Task #1 registered. How would you like to start?"
    assert await prepare_one(settings, store)
    reason = f"git ls-remote (SSH) git@ssh.bitbucket.org:example/ui.git HEAD. {cause}"
    task = await store.task(-42, 10)
    assert task.state == "FAILED" and task.failure == ExecutionFailure("PREPARING", reason, "ui")
    assert any("ui" in line and reason in line for line in caplog.messages)
    assert await deliver_one(bot, store)
    notice = bot.send_message.await_args.kwargs
    assert notice["chat_id"] == -42 and notice["message_thread_id"] == 10
    assert f"PREPARING (ui): {reason}" in notice["text"]
    await handle_update(event(2, "/details"), settings, store)
    assert await deliver_one(bot, store)
    assert f"Repository: ui\nReason: {reason}" in bot.send_message.await_args.kwargs["text"]
    assert marker not in caplog.text and marker not in str(bot.send_message.await_args_list)
    with sqlite3.connect(db_path) as db:
        assert marker not in "\n".join(db.iterdump())


@pytest.mark.parametrize(("error", "cause"), [
    (subprocess.CalledProcessError(128, "git", stderr=b"fatal: Authentication failed for fixture-only-credential"),
     "HTTPS authentication failed. Check the service's Git credentials."),
    (subprocess.TimeoutExpired("git", 300, stderr=b"fixture-only-credential"), "The remote lookup timed out."),
])
def test_https_lookup_diagnostic(error, cause):
    with patch.object(git_transport, "_run_git", side_effect=error), pytest.raises(WorkspaceError) as caught:
        workspace.resolve_branch(GIT_URLS["api"], "")
    assert str(caught.value) == f"git ls-remote (HTTPS) {GIT_URLS['api']} HEAD. {cause}"


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", ["dirty", "branch", "origin", "plain", "symlink", "sha"])
async def test_checkout_conflict_preserves_operator_files(conflict, settings, store, tmp_path, projects):
    await handle_update(event(1), settings, store)
    with patch.object(preparation, "ensure_scaffold", side_effect=asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            await prepare_one(settings, store)
    repo = settings.workspace_root / "1/repos/api"
    if conflict == "dirty":
        (repo / "local").write_text("operator")
    elif conflict == "branch":
        git(repo, "switch", "-c", "operator")
    elif conflict == "origin":
        git(repo, "remote", "set-url", "origin", projects["ui"]["url"])
    elif conflict == "sha":
        commit(repo, "operator")
    else:
        repo.rename(tmp_path / "original")
        if conflict == "plain":
            repo.mkdir()
            (repo / "local").write_text("operator")
        else:
            repo.symlink_to(tmp_path / "original", target_is_directory=True)
    await prepare_one(settings, store)
    task = await store.task(-42, 10)
    assert task.state == "FAILED" and task.failure.project == "api"
    if conflict in {"dirty", "plain"}:
        assert (repo / "local").read_text() == "operator"
    elif conflict == "symlink":
        assert repo.is_symlink()
    elif conflict == "sha":
        assert (repo / "operator").is_file()
    elif conflict == "branch":
        assert git(repo, "branch", "--show-current") == "operator"
    else:
        assert git(repo, "config", "remote.origin.url") == projects["ui"]["url"]


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ["../outside", "/outside", ".", ".."])
async def test_alias_cannot_escape(alias, settings, store, projects):
    projects[alias] = projects["api"]
    await handle_update(event(1, f"repos: {alias}\nRequest"), settings, store)
    await prepare_one(settings, store)
    task = await store.task(-42, 10)
    assert task.state == "FAILED" and task.failure.project == alias
    assert "single directory name" in task.failure.reason
    assert not (settings.workspace_root / "1/outside").exists()


@pytest.mark.asyncio
async def test_failure_notification_and_inspection(settings, store, bot, open_store, projects, tmp_path):
    await handle_update(event(1, "repos: api, ui\nRequest"), settings, store)
    await deliver_one(bot, store)
    resolve = preparation.resolve_branch

    def lose_access_after_resolution(url, target, settings):
        base = resolve(url, target, settings)
        if url == projects["ui"]["url"]:
            (tmp_path / "ui").rename(tmp_path / "offline")
        return base

    with patch.object(preparation, "resolve_branch", lose_access_after_resolution):
        await prepare_one(settings, store)
    assert (settings.workspace_root / "1/repos/api/.git").is_dir()
    bot.send_message.side_effect = TelegramNetworkError(SendMessage(chat_id=-42, text="x"), "offline")
    with patch("harn.telegram.time", return_value=100):
        assert await deliver_one(bot, store)
        assert not await deliver_one(bot, store)
    await store.engine.dispose()
    store = await open_store()
    bot.send_message.side_effect = None
    assert await deliver_one(bot, store)
    text = bot.send_message.await_args.kwargs["text"]
    assert "Task #1" in text and "PREPARING (ui)" in text and "Could not clone" in text
    assert bot.send_message.await_args.kwargs == dict(chat_id=-42, message_thread_id=10, text=text)
    await handle_update(event(2, "/status"), settings, store)
    await deliver_one(bot, store)
    assert bot.send_message.await_args.kwargs["text"].startswith("Task #1 · FAILED\nBlocked at PREPARING · ui:")
    await handle_update(event(3, "/details"), settings, store)
    await deliver_one(bot, store)
    assert "Stage: PREPARING\nRepository: ui\nReason: Could not clone" in bot.send_message.await_args.kwargs["text"]


@pytest.mark.asyncio
async def test_workspace_wide_failure(settings, store, projects):
    settings.workspace_root.touch()
    await handle_update(event(11), settings, store)
    await prepare_one(settings, store)
    task = await store.task(-42, 10)
    assert task.state == "FAILED" and task.failure.stage == "PREPARING"
    assert task.failure.project is None and str(settings.workspace_root) in task.failure.reason


@pytest.mark.asyncio
async def test_atomic_failure_and_retry(settings, store, db_path, projects):
    await handle_update(event(1), settings, store)
    job = await store.claim_preparation()
    with sqlite3.connect(db_path) as db:
        db.execute("""CREATE TRIGGER reject BEFORE INSERT ON preparation_events
                      BEGIN SELECT RAISE(ABORT, 'test'); END""")
    failure = ExecutionFailure("PREPARING", "Failed")
    with pytest.raises(IntegrityError):
        await store.finish_preparation(job, failure)
    with pytest.raises(IntegrityError):
        await store.finish_preparation(job, None)
    assert state(db_path) == [(1, "PREPARING", 1)] and (await store.task(-42, 10)).failure is None
    with sqlite3.connect(db_path) as db:
        db.execute("DROP TRIGGER reject")
    await store.finish_preparation(job, failure)
    await store.finish_preparation(job, failure)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT task_id, attempt FROM preparation_events").fetchall() == [(1, 1)]
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON processed_updates
                      BEGIN SELECT RAISE(ABORT, 'test'); END""")
    with pytest.raises(IntegrityError):
        await handle_update(event(2, "/retry"), settings, store)
    assert not await store.was_processed(2)
    assert state(db_path) == [(1, "FAILED", 1)]


@pytest.mark.asyncio
async def test_retry_after_catalog_correction_and_handoff_restart(
    settings, store, projects, publish_catalog, tmp_path, bot, caplog, open_store,
):
    del projects["ui"]["verification_command"]
    publish_catalog()
    await handle_update(event(1, "repos: api, ui\nPrepare both"), settings, store)
    await deliver_one(bot, store)
    await prepare_one(settings, store)
    await deliver_one(bot, store)
    await handle_update(event(2, "/details"), settings, store)
    await deliver_one(bot, store)
    original = bot.send_message.await_args.kwargs["text"]
    assert "Task #1 · FAILED" in original and "Repository: ui" in original and "verification_command" in original
    saved = (await store.project_bases(1))["api"]

    projects["ui"]["verification_command"] = "npm test"
    projects["api"].update(verification_image="python:3.13", target_branch="trunk")
    publish_catalog()
    commit(tmp_path / "api", "later")
    await handle_update(event(3, "/retry"), settings, store)
    await deliver_one(bot, store)
    await handle_update(event(4, "/details"), settings, store)
    await deliver_one(bot, store)
    pending = bot.send_message.await_args.kwargs["text"]
    assert "Task #1 · Spec" in pending and "verification_command" not in pending
    job = await store.claim_preparation()
    caplog.set_level(logging.INFO)
    assert await prepare_one(settings, store)
    await store.engine.dispose()
    store = await open_store()
    await store.finish_preparation(job, None)
    assert not await prepare_one(settings, store)
    assert sum("Task #1: PREPARING → SPEC_DRAFTING" in line for line in caplog.messages) == 1
    bases = await store.project_bases(1)
    assert (bases["api"].branch, bases["api"].sha) == (saved.branch, saved.sha)
    assert git(settings.workspace_root / "1/repos/api", "rev-parse", "HEAD") == saved.sha
    assert bases["api"].verification_image == "python:3.13"
    assert bases["ui"].verification_command == "npm test"
    assert await deliver_one(bot, store)
    notice = bot.send_message.await_args.kwargs
    assert notice["chat_id"] == -42 and notice["message_thread_id"] == 10
    heading, explanation = notice["text"].split("\n")
    assert heading == "Task #1 · Spec" and "workspace is ready" in explanation
    assert "drafting is queued" in explanation
    assert not await deliver_one(bot, store)
    await handle_update(event(5, "/details"), settings, store)
    await deliver_one(bot, store)
    details = bot.send_message.await_args.kwargs["text"]
    assert explanation in details and "Latest execution failure" not in details


@pytest.mark.asyncio
async def test_retry_from_two_members_and_replay(settings, store, bot, projects, db_path, tmp_path, open_store):
    settings.allowed_user_ids = frozenset({7, 8})
    del projects["ui"]["verification_command"]
    await handle_update(event(10, "repos: api, ui\nTwo projects"), settings, store)
    await prepare_one(settings, store)
    saved = (await store.project_bases(1))["api"]
    assert state(db_path) == [(1, "FAILED", 1)]
    assert (await store.task(-42, 10)).failure.project == "ui"
    projects["ui"]["verification_command"] = "pytest"
    commit(tmp_path / "api", "later")
    updates = [event(11, "/retry@HarnBot", user_id=8), event(12, "/retry", user_id=8)]
    await asyncio.gather(*(handle_update(update, settings, store, bot) for update in updates))
    with sqlite3.connect(db_path) as db:
        replies = db.execute("SELECT reply FROM processed_updates WHERE update_id IN (11,12)").fetchall()
    assert sorted(reply[0] for reply in replies) == [
        "Resuming preparation for task #1.", "Task #1 is PREPARING. Use /retry after a preparation, exploration, drafting, recording, implementation, verification or publication failure."
    ]
    await store.engine.dispose()
    store = await open_store()
    for update in updates:
        await handle_update(update, settings, store, bot)
    assert state(db_path) == [(1, "PREPARING", 2)]
    await prepare_one(settings, store)
    assert state(db_path) == [(1, "SPEC_DRAFTING", 2)] and (await store.project_bases(1))["api"] == saved
    assert listed_changes(settings.workspace_root / "1") == ["task-1"]
    assert (await store.task(-42, 10)).failure.project == "ui"


@pytest.mark.asyncio
async def test_crash_after_scaffold_before_handoff(settings, store, projects, open_store):
    await handle_update(event(1), settings, store)
    root = settings.workspace_root / "1"
    with patch.object(store, "finish_preparation", side_effect=asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            await prepare_one(settings, store)
    assert (await store.task(-42, 10)).state == "PREPARING"
    assert listed_changes(root) == ["task-1"]
    metadata = root / "openspec/changes/task-1/.openspec.yaml"
    original = metadata.stat()
    await store.engine.dispose()
    store = await open_store()
    with patch.object(preparation, "load_catalog", side_effect=AssertionError("Resolved twice")):
        await prepare_one(settings, store)
    assert (await store.task(-42, 10)).state == "SPEC_DRAFTING"
    assert metadata.stat().st_ino == original.st_ino
    assert listed_changes(root) == ["task-1"]
    assert not await prepare_one(settings, store)


@pytest.mark.asyncio
async def test_staged_transfer_recovers_without_remote(settings, store, projects, tmp_path):
    run_git = workspace.git

    def stop_before_checkout(*args, **kwargs):
        if args[0] == "checkout":
            raise asyncio.CancelledError()
        return run_git(*args, **kwargs)

    await handle_update(event(1), settings, store)
    with patch.object(workspace, "git", stop_before_checkout):
        with pytest.raises(asyncio.CancelledError):
            await prepare_one(settings, store)
    (tmp_path / "api").rename(tmp_path / "offline")
    saved = (await store.project_bases(1))["api"]
    projects["api"].update(target_branch="changed", verification_command="corrected")
    await prepare_one(settings, store)
    assert (await store.task(-42, 10)).state == "SPEC_DRAFTING"
    resumed = (await store.project_bases(1))["api"]
    assert (resumed.branch, resumed.sha, resumed.verification_command) == (saved.branch, saved.sha, "corrected")
    assert git(settings.workspace_root / "1/repos/api", "rev-parse", "HEAD") == saved.sha


@pytest.mark.asyncio
async def test_resume_retry_before_older_new_task(settings, store, db_path, projects):
    await handle_update(event(1), settings, store)
    await handle_update(event(2, thread_id=11), settings, store)
    # An accepted retry can be scheduled while there is an older registration in the queue.
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE tasks SET state='FAILED', preparation_attempt=1 WHERE id=2")
    await store.record_failure(2, "PREPARING", "Could not read catalog.")
    await handle_update(event(3, "/retry", thread_id=11), settings, store)
    await prepare_one(settings, store)
    assert state(db_path) == [(1, "NEW", 0), (2, "SPEC_DRAFTING", 2)]


@pytest.mark.asyncio
async def test_upgrade_prepares_original_new_task_without_update(db_path, open_store, settings, projects):
    db_path.parent.mkdir()
    urls = {alias: entry["url"] for alias, entry in projects.items()}
    with sqlite3.connect(db_path) as db:
        db.executescript("""
            CREATE TABLE tasks (
                id INTEGER PRIMARY KEY, chat_id INTEGER, thread_id INTEGER, user_id INTEGER,
                state TEXT, description TEXT, projects TEXT, created_at TEXT, latest_failure TEXT,
                UNIQUE(chat_id, thread_id)
            );
            CREATE TABLE processed_updates (
                update_id INTEGER PRIMARY KEY, task_id INTEGER, chat_id INTEGER, thread_id INTEGER,
                reply TEXT, next_attempt_at INTEGER DEFAULT 0
            );
            INSERT INTO processed_updates VALUES (35, 42, -42, 12, 'Task #42 registered.', 120);
        """)
        db.execute("INSERT INTO tasks VALUES (42,-42,12,7,'NEW','Legacy task',?,NULL,NULL)", (json.dumps(urls),))
    store = await open_store()
    await store.engine.dispose()
    store = await open_store()
    assert await prepare_one(settings, store)
    task = await store.task(-42, 12)
    assert (task.id, task.state, task.description, task.projects) == (42, "SPEC_DRAFTING", "Legacy task", urls)
    notice = await store.next_reply(119)
    assert notice.source == "preparation" and notice.thread_id == 12 and "workspace is ready" in notice.text
    await store.set_next_attempt(notice, None)
    assert await store.next_reply(119) is None
    assert (await store.next_reply(120)).text == "Task #42 registered."
    assert listed_changes(settings.workspace_root / "42") == ["task-42"]


@pytest.mark.asyncio
async def test_final_handoff_rechecks_first_checkout(settings, store, projects):
    await handle_update(event(1, "repos: api, ui\nCheck both"), settings, store)
    clone = preparation.prepare_checkout

    def change_during_second_checkout(root, alias, base, branch, settings):
        clone(root, alias, base, branch, settings)
        if alias == "ui":
            (root / "repos/api/initial").write_text("operator edit")

    with patch.object(preparation, "prepare_checkout", change_during_second_checkout):
        await prepare_one(settings, store)
    task = await store.task(-42, 10)
    assert task.state == "FAILED" and task.failure.project == "api" and "local changes" in task.failure.reason
    assert (settings.workspace_root / "1/repos/api/initial").read_text() == "operator edit"


@pytest.mark.asyncio
async def test_provider_retry_keeps_default_base_after_branch_change(settings, store, projects, tmp_path):
    git(tmp_path / "api", "checkout", "trunk")
    await handle_update(event(1, "repos: api, ui\nPrepare both"), settings, store)
    with patch.object(preparation, "ensure_scaffold", side_effect=WorkspaceError("Interrupted")):
        await prepare_one(settings, store)
    saved = await store.project_bases(1)
    assert saved["api"].sha == git(tmp_path / "api", "rev-parse", "develop")
    assert saved["ui"].branch == "trunk"
    git(tmp_path / "ui", "checkout", "-qb", "new-default")
    assert commit(tmp_path / "ui", "new") != saved["ui"].sha
    projects["ui"]["url"] = "git@ssh.bitbucket.org:example/ui.git"
    await handle_update(event(2, "/retry"), settings, store)
    with patch.object(preparation, "resolve_branch", side_effect=AssertionError("Base changed")):
        assert await prepare_one(settings, store)
    assert (await store.task(-42, 10)).state == "SPEC_DRAFTING"
    assert await store.project_bases(1) == saved


@pytest.mark.parametrize("url", ["https://secret@bitbucket.org/example/ui", "git@unknown.org:example/api"])
def test_invalid_provider_fails_before_git(url):
    with patch.object(git_transport, "_run_git") as run, pytest.raises(WorkspaceError) as error:
        workspace.resolve_branch(url, "develop")
    run.assert_not_called()
    assert "secret" not in str(error.value)


@pytest.mark.asyncio
async def test_save_trusted_profile_with_base(projects, settings, store, db_path):
    saved = json.dumps({"revision": "c"*40, "image": "build://api", "manifest": "inputs=[]",
                        "recipes": ["FROM test@sha256:" + "a"*64]})
    projects["api"].update(verification_image="build://api", _verification_profile=saved)
    await handle_update(event(1, "repos: api\nTest a profile"), settings, store)
    assert await prepare_one(settings, store)
    projects["api"]["_verification_profile"] = "later catalog settings"
    with sqlite3.connect(db_path) as db:
        assert db.execute("""
            SELECT verification_image,snapshot FROM project_bases JOIN verification_profiles USING(task_id,alias)
        """).fetchall() == [("build://api", saved)]


@pytest.mark.asyncio
async def test_rejected_bitbucket_token_in_details(settings, store, db_path, projects, bot, caplog):
    from pydantic import SecretStr

    marker = "fixture-only-credential"
    settings.bitbucket_api_token = SecretStr(marker)
    await handle_update(event(1, "repos: ui\nPrepare UI"), settings, store)
    assert await deliver_one(bot, store)
    denied = subprocess.CalledProcessError(128, "git", stderr=f"fatal: Authentication failed {marker}".encode())
    with patch.object(git_transport, "_run_git", side_effect=denied) as run:
        assert await prepare_one(settings, store)
        run.assert_called_once()
    reason = (await store.task(-42, 10)).failure.reason
    assert "git ls-remote (HTTPS) https://bitbucket.org/example/ui.git" in reason
    assert "authentication failed" in reason and "HARN_BITBUCKET_API_TOKEN" in reason
    assert reason in caplog.text
    assert await deliver_one(bot, store)
    await handle_update(event(2, "/details"), settings, store)
    assert await deliver_one(bot, store)
    assert f"Repository: ui\nReason: {reason}" in bot.send_message.await_args.kwargs["text"]
    assert marker not in caplog.text + str(bot.send_message.await_args_list)
    with sqlite3.connect(db_path) as db:
        assert marker not in "\n".join(db.iterdump())
