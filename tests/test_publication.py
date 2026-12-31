import ast
import asyncio
import sqlite3
from dataclasses import replace
from pathlib import Path
from time import time
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from harn.commands import HELP, task_details
from harn.delivery import dispatch
from harn.draft_runs import DraftQueue
from harn.git_providers import provider_for
from harn.git_urls import Repository
from harn.interfaces import Delivery, Failure, ProviderError, PullRequest, PullState, RunEvent
from harn.publication import PublicationError, publish_one
from harn.publication_runs import PublicationQueue
from harn.telegram import deliver_one, handle_update
from harn.turns import process_turn
from harn.verification_runs import VerificationQueue
from tests.fixtures import GIT_URLS, event
from tests.test_drafting import output
from tests.test_implementation import COMMIT, launch, projects, recorded_task, runtime_for
from tests.test_recording import TOPIC, commit, git
from tests.test_verification import handoff, passed, retry

pytestmark = pytest.mark.asyncio


class Remotes:
    def __init__(self):
        self.tips = {}
        self.prs = {}
        self.pushes = []
        self.posts = []
        self.lookups = []
        self.preflight = Mock()
        self.adapters = {Repository.parse(url): provider_for(Repository.parse(url)) for url in GIT_URLS.values()}
        for repo, adapter in self.adapters.items():
            adapter.find_pull_request = AsyncMock(side_effect=self.lookup(repo))
            adapter.create_pull_request = AsyncMock(side_effect=self.create(repo))

    def provider(self, repo):
        return self.adapters.get(repo) or provider_for(repo)

    def tip(self, batch, project):
        return self.tips.get(project.repository)

    def push(self, batch, project):
        assert project.repository not in self.tips
        self.pushes.append(project.alias)
        self.tips[project.repository] = project.sha

    def lookup(self, repo):
        async def find(source, target):
            self.lookups.append((repo, source, target))
            return self.prs.get(repo)
        return find

    def create(self, repo):
        async def post(source, target, title, link):
            self.posts.append(repo)
            path = self.adapters[repo].pull_path
            pr = PullRequest(repo, source, target, 7, f"https://{repo.host}/{repo.path}/{path}/7",
                             PullState.OPEN, self.tips[repo], f"Approved specification: {link}")
            self.prs[repo] = pr
            return pr
        return post

    def queue(self, store):
        return PublicationQueue(store.engine, self.provider)

    async def run(self, store, git_adapter=None):
        return await publish_one(self.queue(store), git_adapter or self, self.provider)


async def verified(settings, store, tmp_path, changed=("api", "ui")):
    settings.meta_repo_url = "https://github.com/team/meta"
    run, root = await handoff(settings, store, tmp_path, changed)
    checks = VerificationQueue(store.engine)
    for alias in GIT_URLS:
        await passed(checks, alias)
    return root


@pytest.mark.parametrize("query", [
    "DELETE FROM verification_requests",
    "DELETE FROM verification_projects WHERE alias='ui'",
    "DELETE FROM verification_runs WHERE alias='ui'",
    "UPDATE verification_runs SET implementation_id='old' WHERE alias='ui'",
    "UPDATE verification_runs SET state='failed' WHERE alias='ui'",
    "UPDATE verification_runs SET exit_code=1 WHERE alias='ui'",
    "UPDATE verification_runs SET sha='bad' WHERE alias='ui'",
    "UPDATE verification_projects SET base='old' WHERE alias='api'",
    "UPDATE verification_requests SET revision=2",
    "UPDATE verification_requests SET spec_commit='old'",
    "UPDATE draft_approvals SET sha256='stale'",
    "UPDATE draft_revisions SET archive=x'00'",
    "UPDATE spec_recordings SET commit_url='https://github.com/team/meta/commit/bad'",
    "UPDATE project_bases SET url='https://github.com/another/owner' WHERE alias='ui'",
    "DELETE FROM implementation_heads WHERE alias='api'",
])
async def test_invalid_evidence(query, settings, store, tmp_path, db_path):
    await verified(settings, store, tmp_path)
    with sqlite3.connect(db_path) as db:
        db.execute(query)
    remote = Remotes()
    await remote.run(store)
    task = await store.task(-42, TOPIC)
    assert task.state == "FAILED" and task.failure.stage == "PUBLISHING"
    remote.preflight.assert_not_called()
    assert not remote.posts and not remote.pushes


async def test_upgrade_and_claim(settings, store, tmp_path, open_store, db_path):
    await verified(settings, store, tmp_path)
    await store.engine.dispose()
    with sqlite3.connect(db_path) as db:
        for table in ("publication_events", "publications", "publication_batches"):
            db.execute(f"DROP TABLE {table}")
        for n, state in enumerate(["VERIFYING", "DONE"], 4):
            db.execute("""INSERT INTO tasks(id,chat_id,thread_id,user_id,state,description,projects)
                          VALUES (?,-42,?,7,?,'other','{}')""", (n, TOPIC + n, state))
        before = db.execute("SELECT * FROM tasks ORDER BY id").fetchall()
    guide = Path("docs/staging.md").read_text().split("## Upgrade to automatic publication")[1]
    queries = [q.split('"')[0] for q in guide.split('db "')[1:4]]
    with sqlite3.connect(db_path) as db:
        assert [r[2] for r in db.execute(queries[0])] == ["PUBLISHING", "VERIFYING", "DONE"]
        assert [r[1] for r in db.execute(queries[1])] == ["api", "ui"]
    for _ in range(2):
        store = await open_store()
        with sqlite3.connect(db_path) as db:
            assert db.execute("SELECT * FROM tasks ORDER BY id").fetchall() == before
    remote = Remotes()
    queue = remote.queue(store)
    claims = await asyncio.gather(queue.claim(), remote.queue(store).claim())
    assert claims.count(None) == 1
    with sqlite3.connect(db_path) as db:
        assert [r[3] for r in db.execute(queries[2])] == ["api", "ui"]
    batch = next(b for b in claims if b)
    assert batch.task_id == 3 and batch.approval == COMMIT[1]
    assert await queue.claim() is None
    await queue.recover()
    recovered = await queue.claim()
    assert recovered != batch and replace(recovered, token=batch.token) == batch
    await queue.finish(batch, PublicationError(None, "replay", "late"))
    assert (await store.task(-42, TOPIC)).state == "PUBLISHING"
    assert await queue.claim() is None


@pytest.mark.parametrize("changed", [(), ("api",), ("ui",), ("api", "ui")])
async def test_handoff(changed, settings, store, tmp_path, db_path):
    await verified(settings, store, tmp_path, changed)
    remote = Remotes()
    assert await remote.run(store) == bool(changed)
    assert remote.pushes == list(changed)
    assert remote.posts == [Repository.parse(GIT_URLS[p]) for p in changed]
    assert not await remote.run(store)
    task = await store.task(-42, TOPIC)
    assert task.state == ("IMPLEMENTED" if changed else "DONE")
    details = task_details(task)
    assert details.count("passed (exit 0)") == 2
    assert all(pr.url in details and COMMIT[1] in pr.description for pr in remote.prs.values())
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM publications").fetchone() == (len(changed),)
        assert db.execute("SELECT count(*) FROM publication_events").fetchone() == (int(bool(changed)),)


async def test_core_dependencies():
    for name in ("commands", "interfaces", "publication", "publication_runs", "storage", "turns", "delivery",
                 "draft_runs", "verification_runs"):
        tree = ast.parse(Path("harn", name + ".py").read_text())
        forbidden = {"docker", "aiogram", "httpx", "requests", "telegram", "git_providers", "provider_http"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in forbidden
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                assert not forbidden.intersection(a.name.split(".")[0] for a in node.names)


async def test_legacy_publication_is_implemented_and_status_shows_progress(settings, store, tmp_path, open_store, bot):
    await verified(settings, store, tmp_path, ("api",))
    await Remotes().run(store)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE tasks SET state='DONE' WHERE id=3")
        for table in ("publication_events", "draft_events", "preparation_events", "processed_updates"):
            await conn.exec_driver_sql(f"UPDATE {table} SET next_attempt_at=NULL")
    store = await open_store()
    await handle_update(event(400, "/status", thread_id=TOPIC), settings, store)
    assert await deliver_one(bot, store)
    text = bot.send_message.await_args.kwargs["text"]
    assert text.startswith("Task #3 · Awaiting release\nAutomation: OFF")
    assert "api\n⬜ Awaiting release" in text and "Release progress: 0/1" in text


@pytest.mark.parametrize("alias", ["api", "ui"])
async def test_replay_adapters(alias, settings, store, tmp_path, open_store):
    settings.meta_repo_url = "https://github.com/team/meta"
    await recorded_task(store, settings, settings.database_path)
    root = await projects(store, settings, tmp_path)
    runtime = runtime_for(settings, root)
    run = await launch(DraftQueue(store.engine, settings), runtime)
    commit(root / "repos" / alias, "new", b"verified")
    store = await open_store()
    queue = DraftQueue(store.engine, settings)
    assert await queue.next_run(int(time()), 120) == run
    runtime.observe.return_value = RunEvent("finished", output(str(uuid4()), '{"changes":"new","tests":"ok"}'))
    await process_turn(queue, runtime, run, settings)
    await process_turn(queue, runtime, run, settings)
    checks = VerificationQueue(store.engine)
    for project in GIT_URLS:
        await passed(checks, project)
    remote = Remotes()
    repo = Repository.parse(GIT_URLS[alias])

    async def accepted(*args):
        await remote.create(repo)(*args)
        raise asyncio.CancelledError

    remote.adapters[repo].create_pull_request.side_effect = accepted
    with pytest.raises(asyncio.CancelledError):
        await remote.run(store)
    assert (await store.task(-42, TOPIC)).state == "PUBLISHING"
    store = await open_store()
    await remote.queue(store).recover()
    assert await remote.run(store)
    assert (await store.task(-42, TOPIC)).state == "IMPLEMENTED"
    assert remote.posts == [repo] and remote.pushes == [alias]
    assert sum(" · IMPLEMENTED" in entry for entry in await store.history(3)) == 1
    notifier = AsyncMock()
    notifier.deliver.side_effect = lambda reply: Delivery(retry_after=10) if reply.source == "publication" else Delivery()
    while await dispatch(store, notifier, 100):
        pass
    store = await open_store()
    assert not await dispatch(store, notifier, 109)
    notifier.deliver.side_effect = None
    notifier.deliver.return_value = Delivery(701, 110)
    assert await dispatch(store, notifier, 110)
    assert remote.prs[repo].url in notifier.deliver.await_args.args[0].text
    assert await dispatch(store, notifier, 110)
    assert notifier.deliver.await_args.args[0].source == "release_progress"
    assert "Awaiting release" in notifier.deliver.await_args.args[0].text
    assert not await dispatch(store, notifier, 110)
    assert not await remote.run(store)


@pytest.mark.parametrize("case", ["lost", "crash", "conflict", "unreadable", "absent", "matched"])
async def test_push_reconciliation(case, settings, store, tmp_path, db_path, open_store):
    root = await verified(settings, store, tmp_path, ("api",))
    repo = Repository.parse(GIT_URLS["api"])
    sha = git(root / "repos/api", "rev-parse", "HEAD").decode().strip()
    base = git(root / "repos/api", "rev-parse", "HEAD^").decode().strip()
    remote = Remotes()
    push = remote.push

    def interrupt(batch, project):
        with sqlite3.connect(db_path) as db:
            assert db.execute("SELECT phase FROM publications").fetchone() == ("pushing",)
        if case != "absent":
            push(batch, project)
        if case == "crash":
            raise asyncio.CancelledError
        raise PublicationError(project.alias, "push", "Lost response.")

    remote.push = Mock(side_effect=interrupt)
    if case in ("conflict", "matched"):
        remote.tips[repo] = base if case == "conflict" else sha
    elif case == "unreadable":
        remote.tip = Mock(side_effect=PublicationError("api", "lookup", "Unreadable."))
    if case == "crash":
        with pytest.raises(asyncio.CancelledError):
            await remote.run(store)
        store = await open_store()
        await remote.queue(store).recover()
    await remote.run(store)
    task = await store.task(-42, TOPIC)
    if case in ("conflict", "unreadable", "absent"):
        assert task.state == "FAILED" and not remote.posts and not remote.lookups
        if case == "conflict":
            assert base in task.failure.reason and sha in task.failure.reason
            assert remote.tips[repo] == base
    else:
        assert task.state == "IMPLEMENTED" and remote.posts == [repo]
    assert remote.push.call_count == int(case in ("lost", "crash", "absent"))


@pytest.mark.parametrize("problem", ["ok", "terminal", "sha", "target", "source", "repository", "link", "suffix"])
async def test_existing_pr(problem, settings, store, tmp_path):
    root = await verified(settings, store, tmp_path, ("api",))
    remote = Remotes()
    repo = Repository.parse(GIT_URLS["api"])
    remote.tips[repo] = git(root / "repos/api", "rev-parse", "HEAD").decode().strip()
    pr = await remote.create(repo)("ai/task-3", "main", "Title", COMMIT[1])
    remote.posts.clear()
    changes = {"ok": {}, "terminal": {"state": PullState.MERGED}, "sha": {"sha": "0" * 40},
               "target": {"target": "other"}, "source": {"source": "other"},
               "repository": {"repository": Repository.parse(GIT_URLS["ui"])},
               "link": {"description": "old"}, "suffix": {"description": COMMIT[1] + "123"}}
    remote.prs[repo] = replace(pr, **changes[problem])
    await remote.run(store)
    task = await store.task(-42, TOPIC)
    assert task.state == ("IMPLEMENTED" if problem == "ok" else "FAILED")
    assert not remote.pushes and not remote.posts


async def test_v2_and_saved_targets(settings, store, tmp_path, db_path):
    await verified(settings, store, tmp_path)
    sha = "f" * 40
    link = "https://bitbucket.org/team/specs/commits/" + sha
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE project_bases SET branch='develop' WHERE alias='api'")
        db.execute("UPDATE draft_revisions SET revision=2")
        db.execute("UPDATE draft_approvals SET revision=2")
        db.execute("""UPDATE spec_recordings SET revision=2,repo_url='https://bitbucket.org/team/specs',
                      commit_url=?,commit_sha=?""", (link, sha))
        db.execute("UPDATE draft_runs SET revision=2,spec_commit=? WHERE stage='IMPLEMENTING'", (sha,))
        db.execute("UPDATE verification_requests SET revision=2,spec_commit=?", (sha,))
    remote = Remotes()
    for adapter in remote.adapters.values():
        adapter.resolve_branch = Mock(side_effect=AssertionError("Do not resolve a new default."))
    await remote.run(store)
    assert (await store.task(-42, TOPIC)).state == "IMPLEMENTED"
    assert [r.target for r in remote.prs.values()] == ["develop", "main"]
    assert all(link in r.description and COMMIT[1] not in r.description for r in remote.prs.values())
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT provider,approval,pr_number,pr_url FROM publications ORDER BY rowid").fetchall() == [
            (repo.host, link, pr.number, pr.url) for repo, pr in remote.prs.items()]


@pytest.mark.parametrize("case", ["delayed", "unresolved", "denied", "absent"])
async def test_uncertain_create(case, settings, store, tmp_path, db_path, monkeypatch, open_store):
    monkeypatch.setattr("harn.publication.VISIBILITY_DELAYS", (0, 0))
    await verified(settings, store, tmp_path, ("ui",))
    remote = Remotes()
    repo = Repository.parse(GIT_URLS["ui"])
    provider = remote.adapters[repo]

    async def lost(*args):
        with sqlite3.connect(db_path) as db:
            assert db.execute("SELECT phase,create_attempt FROM publications").fetchone() == ("creating", 1)
        if case != "absent":
            await remote.create(repo)(*args)
        raise ProviderError(repo.host, "create", Failure.UNCERTAIN)

    async def lookup(*args):
        if case == "denied" and provider.find_pull_request.await_count > 1:
            raise ProviderError(repo.host, "lookup", Failure.DENIED)
        if case == "delayed" and provider.find_pull_request.await_count == 4:
            return remote.prs[repo]
        return None

    provider.create_pull_request.side_effect = lost
    provider.find_pull_request.side_effect = lookup
    await remote.run(store)
    assert provider.create_pull_request.await_count == 1
    if case != "delayed":
        assert (await store.task(-42, TOPIC)).state == "FAILED"
        store = await open_store()
        assert not await remote.run(store)
        await retry(store, settings)
        provider.find_pull_request.side_effect = remote.lookup(repo)
        provider.create_pull_request.side_effect = remote.create(repo)
        await remote.run(store)
    assert (await store.task(-42, TOPIC)).state == "IMPLEMENTED"
    assert remote.posts == [repo] and remote.pushes == ["ui"]
    assert provider.create_pull_request.await_count == (2 if case == "absent" else 1)
    if case == "absent":
        assert len(remote.lookups) == 3


def run_counts(db_path):
    with sqlite3.connect(db_path) as db:
        return [db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                for table in ("draft_runs", "verification_runs", "publication_batches")]


@pytest.mark.parametrize("case", ["denied", "conflict", "crash", "replaced"])
async def test_partial_publication(case, settings, store, tmp_path, db_path, bot, open_store):
    root = await verified(settings, store, tmp_path)
    while await deliver_one(bot, store):
        pass
    remote = Remotes()
    first, second = remote.adapters
    provider = remote.adapters[second]
    sha = git(root / "repos/ui", "rev-parse", "HEAD").decode().strip()
    if case == "conflict":
        remote.tips[second] = "b" * 40
    elif case == "crash":
        provider.find_pull_request.side_effect = asyncio.CancelledError
    else:
        provider.find_pull_request.side_effect = ProviderError(second.host, "lookup", Failure.DENIED)
    if case == "crash":
        with pytest.raises(asyncio.CancelledError):
            await remote.run(store)
    else:
        await remote.run(store)
    assert remote.posts == [first]
    link = remote.prs[first].url
    counts = run_counts(db_path)
    store = await open_store()
    await remote.queue(store).recover()
    if case != "crash":
        assert not await remote.run(store)
        assert await deliver_one(bot, store)
        notice = bot.send_message.await_args.kwargs
        assert notice["message_thread_id"] == TOPIC
        fields = ["FAILED", "PUBLISHING", "ui", "/retry", link]
        fields += [sha[:7], "b" * 7] if case == "conflict" else ["PR lookup", "access denied"]
        assert all(value in notice["text"] for value in fields)
        for n, command in enumerate(("/status", "/details", "/help"), 250):
            await handle_update(event(n, command, thread_id=TOPIC), settings, store)
            assert await deliver_one(bot, store)
            text = bot.send_message.await_args.kwargs["text"]
            if command == "/status":
                assert text.startswith("Task #3 · FAILED\nBlocked at PUBLISHING · ui:")
            elif command == "/details":
                assert all(value in text for value in fields + [COMMIT[0][:7], "api → main: confirmed", sha[:7]])
                assert COMMIT[0] not in text
                assert bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][0].url == COMMIT[1]
            else:
                assert text == HELP
                retry_line = next(line for line in text.splitlines() if line.startswith("/retry — "))
                assert "publication" in retry_line
        for n, kw in enumerate(({"user_id": 8}, {"thread_id": TOPIC + 1}, {"text": "/retry 3"}), 260):
            await handle_update(event(n, **{"thread_id": TOPIC, "text": "/retry", **kw}), settings, store)
        assert (await store.task(-42, TOPIC)).state == "FAILED"
        await retry(store, settings)
        store = await open_store()
        await handle_update(event(310, "/retry", thread_id=TOPIC), settings, store)
        task = await store.task(-42, TOPIC)
        assert task.state == "PUBLISHING" and task.failure is None and link in task.publication
        with sqlite3.connect(db_path) as db:
            assert db.execute("SELECT count(*) FROM processed_updates WHERE reply LIKE '%Resuming publication%'").fetchone() == (1,)
    if case == "conflict":
        del remote.tips[second]
    if case == "replaced":
        remote.prs[first] = replace(remote.prs[first], number=8, url=link[:-1] + "8")
    provider.find_pull_request.side_effect = remote.lookup(second)
    await remote.run(store)
    assert run_counts(db_path) == counts
    task = await store.task(-42, TOPIC)
    assert link in task.publication
    if case == "replaced":
        assert task.state == "FAILED" and "identity changed" in task.failure.reason
        assert remote.posts == [first]
        return
    assert task.state == "IMPLEMENTED"
    assert remote.posts == [first, second] and remote.pushes == ["api", "ui"]
    assert remote.adapters[first].find_pull_request.await_count == 2
    await retry(store, settings, 350)
    assert not await remote.run(store)
    assert run_counts(db_path) == counts
    with sqlite3.connect(db_path) as db:
        assert all("is IMPLEMENTED" in r[0] for r in db.execute("SELECT reply FROM processed_updates WHERE update_id>=350"))


async def test_atomic_summary_and_delivery(settings, store, tmp_path, db_path, open_store, bot, monkeypatch):
    await verified(settings, store, tmp_path, ("api",))
    while await deliver_one(bot, store):
        pass
    remote = Remotes()
    with sqlite3.connect(db_path) as db:
        db.execute("""CREATE TRIGGER reject_summary BEFORE INSERT ON publication_events
                      BEGIN SELECT RAISE(ABORT,'rollback'); END""")
    with pytest.raises(IntegrityError):
        await remote.run(store)
    assert (await store.task(-42, TOPIC)).state == "PUBLISHING"
    with sqlite3.connect(db_path) as db:
        db.execute("DROP TRIGGER reject_summary")
    store = await open_store()
    await remote.queue(store).recover()
    await remote.run(store)
    task = await store.task(-42, TOPIC)
    assert task.state == "IMPLEMENTED"
    from aiogram.exceptions import TelegramNetworkError
    from aiogram.methods import SendMessage
    bot.send_message.side_effect = TelegramNetworkError(SendMessage(chat_id=-42, text="x"), "offline")
    monkeypatch.setattr("harn.telegram.time", lambda: 100)
    assert await deliver_one(bot, store)
    assert not await deliver_one(bot, store)
    store = await open_store()
    monkeypatch.setattr("harn.telegram.time", lambda: 130)
    bot.send_message.side_effect = None
    assert await deliver_one(bot, store)
    assert bot.send_message.await_args_list[-2] == bot.send_message.await_args
    reply = bot.send_message.await_args.kwargs
    assert reply["message_thread_id"] == TOPIC
    assert "Task #3 · IMPLEMENTED" in reply["text"] and task.verification in reply["text"]
    assert reply["text"].count("https://") == 1 and next(iter(remote.prs.values())).url in reply["text"]
    assert await deliver_one(bot, store)
    assert "Awaiting release" in bot.send_message.await_args.kwargs["text"]
    assert not await deliver_one(bot, store)
    assert not await remote.run(store)
    assert remote.pushes == ["api"] and len(remote.posts) == 1
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT message_id FROM publication_events").fetchall() == [(800,)]


async def test_scheduler_recovers_exclusively(settings, store, tmp_path, monkeypatch):
    from harn import publisher
    await verified(settings, store, tmp_path)
    remote = Remotes()
    claim = await remote.queue(store).claim()
    assert claim.task_id == 3
    monkeypatch.setattr(publisher, "PublicationGit", lambda _: remote)
    monkeypatch.setattr(publisher, "provider_for", lambda repo, settings: remote.provider(repo))
    workers = [asyncio.create_task(publisher.run_publications(settings, store)) for _ in range(2)]
    try:
        async with asyncio.timeout(5):
            while (await store.task(-42, TOPIC)).state == "PUBLISHING":
                await asyncio.sleep(0.02)
        assert (await store.task(-42, TOPIC)).state == "IMPLEMENTED"
        assert remote.pushes == ["api", "ui"] and len(remote.posts) == 2
        remote.preflight.assert_called_once()
    finally:
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
