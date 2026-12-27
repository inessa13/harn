import hashlib
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from harn import preparation
from harn.catalog import CatalogUnavailable, load_catalog
from harn.git_urls import git_remote_url
from harn.telegram import deliver_one, handle_update
from tests.fixtures import CATALOG, GIT_URLS, event, select_draft


def git(repo, *args):
    subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True)


def publish(repo, contents):
    (repo / "projects.toml").write_text(contents, encoding="utf-8")
    git(repo, "add", "projects.toml")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "catalog")


@pytest.fixture
def remote(tmp_path, settings, monkeypatch):
    repo = tmp_path / "remote"
    repo.mkdir()
    git(repo, "init", "-qb", "main")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    git(repo, "config", "--global", f"url.{repo.as_uri()}.insteadOf", str(settings.meta_repo_url))
    return repo


@pytest.mark.parametrize(("url", "expected"), [
    ("https://bitbucket.org/example/ui", GIT_URLS["ui"]),
    ("https://bitbucket.org/example/ui/", GIT_URLS["ui"]),
    ("https://bitbucket.org/example/ui.git", GIT_URLS["ui"]),
    ("https://bitbucket.org/example/ui.git/", GIT_URLS["ui"]),
    ("git@bitbucket.org:example/ui.git", GIT_URLS["ui"]),
    (GIT_URLS["ui"], GIT_URLS["ui"]),
    ("ssh://git@bitbucket.org/example/ui.git", "ssh://git@ssh.bitbucket.org/example/ui.git"),
    ("ssh://git@ssh.bitbucket.org/example/ui.git", "ssh://git@ssh.bitbucket.org/example/ui.git"),
    ("git@bitbucket.org.example:example/ui.git", "git@bitbucket.org.example:example/ui.git"),
    ("https://github.com/example/api", "https://github.com/example/api"),
    ("https://bitbucket.org.example/ui", "https://bitbucket.org.example/ui"),
])
def test_git_remote_url(url, expected):
    assert git_remote_url(url) == expected


def test_bitbucket_catalog_refreshes_existing_https_cache_over_ssh(remote, settings):
    settings.meta_repo_url = "https://bitbucket.org/example/meta"
    settings.meta_repo_branch = "main"
    publish(remote, "[projects.cached]")
    # Seed the cache created by a deployment that fetched over HTTPS.
    key = hashlib.sha256(f"{settings.meta_repo_url}\0refs/heads/main".encode()).hexdigest()
    cache = settings.database_path.parent / "catalog" / key / "meta.git"
    cache.mkdir(parents=True)
    git(cache, "init", "--bare")
    git(cache, "fetch", remote.as_uri(), "refs/heads/main:refs/harn/last-good")
    assert load_catalog(settings) == {"cached": {}}

    publish(remote, "[projects.updated]")
    git(remote, "config", "--global", "--add", f"url.{remote.as_uri()}.insteadOf", "git@ssh.bitbucket.org:example/meta.git")
    assert load_catalog(settings) == {"updated": {}}
    remote.rename(remote.with_suffix(".offline"))
    assert load_catalog(settings) == {"updated": {}}


def test_selected_branch_and_remote_head_have_separate_snapshots(remote, settings, caplog):
    with pytest.raises(CatalogUnavailable):
        load_catalog(settings)
    publish(remote, '[projects.main]\nurl = "main"')
    git(remote, "checkout", "-qb", "develop")
    publish(remote, '[projects.dev]\nurl = "develop"')
    git(remote, "checkout", "main")
    (remote / "projects.toml").unlink()
    assert list(load_catalog(settings)) == ["main"]
    settings.meta_repo_branch = "develop"
    assert list(load_catalog(settings)) == ["dev"]

    remote.rename(remote.with_suffix(".offline"))
    assert list(load_catalog(settings)) == ["dev"]
    assert "refs/heads/develop" in caplog.text and "git fetch failed" in caplog.text
    settings.meta_repo_branch = ""
    assert list(load_catalog(settings)) == ["main"]
    settings.meta_repo_branch = "missing"
    with pytest.raises(CatalogUnavailable):
        load_catalog(settings)
    other = settings.model_copy(update={"meta_repo_url": f"{settings.meta_repo_url}-other",
                                       "meta_repo_branch": "develop"})
    with pytest.raises(CatalogUnavailable):
        load_catalog(other)

    remote.with_suffix(".offline").rename(remote)
    git(remote, "checkout", "develop")
    settings.meta_repo_branch = ""
    assert list(load_catalog(settings)) == ["dev"]


def test_invalid_catalog_preserves_snapshot_across_restart(remote, settings, caplog):
    publish(remote, "[projects")
    with pytest.raises(CatalogUnavailable):
        load_catalog(settings)
    publish(remote, "[projects.original]")
    assert load_catalog(settings) == {"original": {}}
    publish(remote, "[projects]\ninvalid = 17")
    assert load_catalog(settings) == {"original": {}}
    assert "Invalid [projects] table" in caplog.text
    publish(remote, "[invalid")
    assert load_catalog(settings) == {"original": {}}
    remote.rename(remote.with_suffix(".offline"))
    env = dict(os.environ, HARN_DATABASE_PATH=str(settings.database_path),
               HARN_META_REPO_URL=str(settings.meta_repo_url), HARN_META_REPO_BRANCH="",
               HARN_BOT_TOKEN="test", HARN_CHAT_ID="-42", HARN_ALLOWED_USER_IDS="[7]")
    subprocess.run(
        [sys.executable, "-c", "from harn.catalog import load_catalog; from harn.config import Settings; "
         "assert load_catalog(Settings(_env_file=None)) == {'original': {}}"],
        env=env, check=True,
    )
    remote.with_suffix(".offline").rename(remote)
    publish(remote, "[projects.fixed]")
    assert load_catalog(settings) == {"fixed": {}}


def test_concurrent_refreshes(remote, settings, caplog):
    publish(remote, "[projects.api]")
    with ThreadPoolExecutor(max_workers=6) as threads:
        reads = [threads.submit(load_catalog, settings) for _ in range(10)]
        assert all(read.result() == {"api": {}} for read in reads)
    assert not caplog.records


@pytest.mark.asyncio
async def test_detailed_listing_from_one_committed_snapshot(remote, settings, store, bot):
    git(remote, "checkout", "-qb", "develop")
    settings.meta_repo_branch = "develop"
    publish(remote, '''
[projects.web]
url = "web-url"
[projects.reserved]
url = "  "
[projects.unsafe]
url = "https://user:password@github.com/example/api"
[projects.api]
url = "https://github.com/example/api"
verification_command = """run-long-check-with-multiline-output-and-many-arguments
run-another-check"""
verification_image = "python:3.12"
target_branch = "develop"
options = { required = true, versions = [1, 2] }
''')
    meta = f"selfmeta (Meta-repository) | {settings.meta_repo_url} | develop"
    expected = f"{meta}\napi | https://github.com/example/api | develop\nweb | web-url | Default branch"
    await handle_update(event(1, "/repos@haRNBot", thread_id=None, is_topic=False), settings, store, bot)
    assert await deliver_one(bot, store)
    assert bot.send_message.await_args.kwargs == {"chat_id": -42, "text": expected}
    bot.send_document.assert_not_awaited()

    description = "Project description" * 300
    publish(remote, f'[projects.api]\nurl = "api-url"\ndescription = "{description}"')
    await handle_update(event(2, "/repos"), settings, store, bot)
    publish(remote, "[invalid")
    await handle_update(event(3, "/repos"), settings, store, bot)
    for _ in range(2):
        assert await deliver_one(bot, store)
        args = bot.send_message.await_args.kwargs
        assert args["message_thread_id"] == 10
        assert args["text"] == f"{meta}\napi | api-url | Default branch"
    bot.send_document.assert_not_awaited()
    assert not await deliver_one(bot, store)


@pytest.mark.asyncio
async def test_intake_and_preparation_refresh_independently(remote, settings, store, bot, monkeypatch):
    settings.workspace_root = remote.parent / "workspaces"
    publish(remote, "[projects.reserved]")
    await handle_update(event(1, "/repos"), settings, store, bot)
    assert await deliver_one(bot, store)
    assert "no available project repositories" in bot.send_message.await_args.kwargs["text"]

    entries = []
    for alias in ("api", "ui"):
        url = CATALOG[alias]["url"]
        git(remote, "config", "--global", "--add", f"url.{remote.as_uri()}.insteadOf", GIT_URLS[alias])
        entries.append(f'[projects.{alias}]\nurl = "{url}"\n')
    publish(remote, "".join(entries))
    await handle_update(event(2, "repos: API, Ui\nCheck both projects"), settings, store, bot)
    task = await store.task(-42, 10)
    assert task.state == "NEW"

    verification = 'verification_image = "python"\nverification_command = "pytest"\n'
    publish(remote, "".join(entry + verification for entry in entries))
    checkout = preparation.prepare_checkout

    def prepare_checkout(root, alias, base, branch, settings):
        checkout(root, alias, base, branch, settings)
        if alias == "api":
            publish(remote, entries[0])

    monkeypatch.setattr(preparation, "prepare_checkout", prepare_checkout)
    await select_draft(store, 10)
    assert await preparation.prepare_one(settings, store)
    assert (await store.task(-42, 10)).state == "SPEC_DRAFTING"
    bases = await store.project_bases(task.id)
    assert bases["ui"].verification_command == "pytest"
    assert list(load_catalog(settings)) == ["api"]
