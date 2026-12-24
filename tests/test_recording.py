import asyncio
import hashlib
import sqlite3
import subprocess
from io import BytesIO
from zipfile import ZipFile

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage

from harn.commands import task_details
from harn.git_urls import git_remote_url
from harn.recording import RecordingError, RecordingRepository, record_one
from harn.revisions import binding
from harn.spec_recordings import RecordingQueue
from harn.telegram import deliver_one, handle_update
from tests.fixtures import approval_event, event


pytestmark = pytest.mark.asyncio
TASK_PATH = "openspec/changes/task-3"
TOPIC = 55
FILES = {"proposal.md": b"Approved \r\ntext\r\n", "subdir/\u0444\u0430\u0439\u043b.txt": b"Notes\n", "empty": b""}


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
         "-c", "commit.gpgSign=false", *args], stderr=subprocess.PIPE,
    )


def commit(repo, path, contents):
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(contents)
    git(repo, "add", "--", path)
    git(repo, "commit", "-qm", path)


@pytest.fixture
def remote(settings, tmp_path, monkeypatch):
    bare = tmp_path / "meta.git"
    checkout = tmp_path / "seed"
    bare.mkdir()
    checkout.mkdir()
    git(bare, "init", "--bare", "--initial-branch=default")
    git(checkout, "init", "--initial-branch=default")
    commit(checkout, "keep.txt", b"Preserve me\n")
    commit(checkout, ".gitattributes", b"*.md text eol=lf\n")
    git(checkout, "push", str(bare), "default", "default:explicit", "default:develop")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{bare.as_uri()}.insteadOf")

    def connect(url, branch):
        settings.meta_repo_url = url
        settings.meta_repo_branch = branch
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", git_remote_url(url))
        return bare, checkout

    return connect


def seed_review(db_path, *, rev=1, files=FILES, legacy=False):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, contents in files.items():
            archive.writestr(name, contents)
    snapshot = buffer.getvalue()
    digest = hashlib.sha256(snapshot).hexdigest()
    run = f"draft-{rev}"
    key = binding(run, rev, digest)
    state = "RECORDING_SPEC" if legacy else "WAITING_APPROVAL"
    with sqlite3.connect(db_path) as db:
        db.execute("""
            INSERT INTO tasks(id, chat_id, thread_id, user_id, state, description, projects)
            VALUES (3, -42, ?, 7, ?, 'Test recording', '{}')
            ON CONFLICT(id) DO UPDATE SET state = excluded.state
        """, (TOPIC, state))
        db.execute("""
            INSERT INTO draft_runs(run_id, task_id, input, state, thread_id, cleaned)
            VALUES (?, 3, 'Draft', 'completed', 'saved-thread', 1)
        """, (run,))
        db.execute("""
            INSERT INTO draft_revisions(task_id, revision, run_id, summary, archive, sha256, approval_key)
            VALUES (3, ?, ?, 'Summary', ?, ?, ?)
        """, (rev, run, snapshot, digest, key))
        db.execute("""
            INSERT INTO draft_events(run_id, kind, reply, message_id, next_attempt_at)
            VALUES (?, 'card', '', 801, NULL)
        """, (run,))
        if legacy:
            db.execute("INSERT INTO draft_approvals(task_id, revision, sha256, user_id) VALUES (3, ?, ?, 7)",
                       (rev, digest))
    return approval_event(20 + rev, f"approve:{key}", topic=TOPIC)


async def approve(store, db_path, settings, **kwargs):
    update = seed_review(db_path, **kwargs)
    await handle_update(update, settings, store)
    await handle_update(update, settings, store)


def recordings(db_path):
    with sqlite3.connect(db_path) as db:
        return db.execute("""
            SELECT revision, branch, parent_sha, candidate_sha, commit_sha, commit_url
            FROM spec_recordings ORDER BY revision
        """).fetchall()


def assert_tree(bare, sha, files):
    tree = git(bare, "ls-tree", "-rz", "--name-only", sha, "--", TASK_PATH)
    assert set(tree.decode().rstrip("\0").split("\0")) == {f"{TASK_PATH}/{path}" for path in files}
    for name, expected in files.items():
        assert git(bare, "show", f"{sha}:{TASK_PATH}/{name}") == expected


@pytest.mark.parametrize(("url", "configured", "branch", "link"), [
    ("https://bitbucket.org/team/meta", "develop", "develop", "https://bitbucket.org/team/meta/commits/"),
    ("git@github.com:team/meta.git", "explicit", "explicit", "https://github.com/team/meta/commit/"),
    ("https://bitbucket.org/team/meta", "", "default", "https://bitbucket.org/team/meta/commits/"),
])
async def test_exact_separate_commits(settings, store, db_path, remote, url, configured, branch, link):
    bare, _ = remote(url, configured)
    original = git(bare, "rev-parse", branch).decode().strip()
    queue = RecordingQueue(store.engine)
    approved_files = {**FILES, "obsolete.md": b"Old\r\n"}
    await approve(store, db_path, settings, files=approved_files)
    settings.meta_repo_branch = "different"
    assert await record_one(settings, queue)
    [(rev, saved_branch, parent, candidate, sha, commit_link)] = recordings(db_path)
    assert (rev, saved_branch, parent, candidate, commit_link) == (1, branch, original, sha, link + sha)
    assert_tree(bare, sha, approved_files)
    assert git(bare, "show", f"{sha}:keep.txt") == b"Preserve me\n"
    assert git(bare, "show", f"{sha}:.gitattributes") == b"*.md text eol=lf\n"
    changed = git(bare, "diff-tree", "--no-commit-id", "-r", "-z", "--name-only", original, sha)
    assert set(changed.decode().rstrip("\0").split("\0")) == {f"{TASK_PATH}/{name}" for name in approved_files}
    settings.meta_repo_branch = configured
    files = {"proposal.md": b"Revised\r\n"}
    await approve(store, db_path, settings, rev=2, files=files)
    assert await record_one(settings, queue)
    assert not await record_one(settings, queue)
    _, _, parent, candidate, second, commit_link = recordings(db_path)[1]
    assert second == candidate != sha == parent
    assert_tree(bare, second, files)
    assert_tree(bare, sha, approved_files)
    assert git(bare, "rev-list", "--count", f"{original}..{branch}") == b"2\n"
    task = await store.task(-42, TOPIC)
    assert task.state == "IMPLEMENTING" and second[:7] in task_details(task) and second not in task_details(task)
    await handle_update(event(70, "/status", thread_id=TOPIC), settings, store)
    await handle_update(event(71, "/details", thread_id=TOPIC), settings, store)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT reply FROM processed_updates WHERE update_id = 70").fetchone() == (
            "Task #3 · IMPLEMENTING\nImplementation is queued.",)
        text, markup = db.execute("SELECT reply,markup FROM processed_updates WHERE update_id = 71").fetchone()
        assert second[:7] in text and second not in text and commit_link in markup


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("url,prefix", [
    ("ssh://git@github.com/team/meta.git", "https://github.com/team/meta/commit/"),
    ("git@ssh.bitbucket.org:team/meta.git", "https://bitbucket.org/team/meta/commits/"),
])
async def test_push_accepted_with_lost_response(
    settings, store, open_store, db_path, remote, monkeypatch, bot, restart, url, prefix,
):
    bare, _ = remote(url, "")
    await approve(store, db_path, settings)
    assert await deliver_one(bot, store)  # Approval acknowledgment.
    assert await deliver_one(bot, store)  # Retire the approval button.
    push = RecordingRepository.push
    attempts = []

    async def interrupted(repo, ref, parent, candidate):
        attempts.append(candidate)
        assert recordings(db_path)[0][2:5] == (parent, candidate, None)
        await push(repo, ref, parent, candidate)
        if restart:
            raise asyncio.CancelledError
        raise RecordingError("Simulated push timeout")

    monkeypatch.setattr(RecordingRepository, "push", interrupted)
    if restart:
        with pytest.raises(asyncio.CancelledError):
            await record_one(settings, RecordingQueue(store.engine))
        git(bare, "symbolic-ref", "HEAD", "refs/heads/explicit")
        store = await open_store()
    assert await record_one(settings, RecordingQueue(store.engine))
    [sha] = attempts
    assert recordings(db_path)[0][4:] == (sha, prefix + sha)
    assert_tree(bare, sha, FILES)
    assert git(bare, "rev-parse", "default").decode().strip() == sha
    assert git(bare, "rev-list", "--count", "default") == b"3\n"
    bot.send_message.side_effect = TelegramNetworkError(SendMessage(chat_id=-42, text="test"), "offline")
    monkeypatch.setattr("harn.telegram.time", lambda: 100)
    assert await deliver_one(bot, store)
    assert not await deliver_one(bot, store)
    store = await open_store()
    monkeypatch.setattr("harn.telegram.time", lambda: 130)
    bot.send_message.side_effect = None
    assert await deliver_one(bot, store)
    sent = bot.send_message.await_args.kwargs
    assert sent["message_thread_id"] == TOPIC and sha[:7] in sent["text"] and sha not in sent["text"]
    assert sent["reply_markup"].inline_keyboard[0][0].url == prefix + sha
    assert not await deliver_one(bot, store)
    assert not await record_one(settings, RecordingQueue(store.engine))


@pytest.mark.parametrize("advance", ["unrelated", "overlap", "rewind", "twice"])
async def test_branch_advances_during_push(settings, store, db_path, remote, monkeypatch, advance):
    bare, checkout = remote("https://github.com/team/meta", "default")
    await approve(store, db_path, settings)
    push = RecordingRepository.push
    candidates = []

    async def competing_push(repo, ref, parent, candidate):
        candidates.append(candidate)
        if len(candidates) == 1 or advance == "twice":
            if advance == "rewind":
                git(checkout, "push", "--force", str(bare), "HEAD^:refs/heads/default")
            else:
                path = f"{TASK_PATH}/external" if advance == "overlap" else "external"
                commit(checkout, path, f"Update {len(candidates)}\n".encode())
                git(checkout, "push", str(bare), "default")
        await push(repo, ref, parent, candidate)

    monkeypatch.setattr(RecordingRepository, "push", competing_push)
    assert await record_one(settings, RecordingQueue(store.engine))
    task = await store.task(-42, TOPIC)
    if advance == "unrelated":
        assert task.state == "IMPLEMENTING" and len(candidates) == 2
        assert git(bare, "show", "default:external") == b"Update 1\n"
        assert_tree(bare, candidates[-1], FILES)
    else:
        message = {"overlap": "changed the task tree", "rewind": "was rewritten", "twice": "advanced again"}
        assert task.state == "FAILED"
        assert message[advance] in task_details(task)
        assert recordings(db_path)[0][4] is None


async def test_legacy_retry_and_denied_write(settings, store, db_path, remote, open_store):
    bare, _ = remote("git@ssh.bitbucket.org:team/meta.git", "explicit")
    seed_review(db_path, rev=2, legacy=True)
    with sqlite3.connect(db_path) as db:
        db.execute("DROP TABLE spec_recordings")  # The schema before this deployment.
    store = await open_store()
    queue = RecordingQueue(store.engine)
    assert not await record_one(settings, queue)
    assert "Use /retry" in task_details(await store.task(-42, TOPIC))
    hook = bare / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o700)
    retry = event(40, "/retry", thread_id=TOPIC)
    await asyncio.gather(*(handle_update(update, settings, store)
                           for update in [retry, retry, event(41, "/retry", thread_id=TOPIC)]))
    assert await record_one(settings, queue)
    task = await store.task(-42, TOPIC)
    assert task.state == "FAILED" and task.failure.stage == "RECORDING_SPEC"
    assert "write access" in task_details(task)
    [(rev, branch, _, candidate, sha, _)] = recordings(db_path)
    assert rev == 2 and branch == "explicit" and candidate and sha is None
    hook.unlink()
    await handle_update(retry, settings, store)
    assert not await record_one(settings, queue)
    settings.meta_repo_branch = "default"
    await handle_update(event(42, "/retry", thread_id=TOPIC), settings, store)
    assert (await store.task(-42, TOPIC)).failure is None
    assert await record_one(settings, queue)
    assert (await store.task(-42, TOPIC)).state == "IMPLEMENTING"
    [(rev, branch, _, retried_candidate, sha, _)] = recordings(db_path)
    assert (rev, branch) == (2, "explicit")
    assert sha == retried_candidate == candidate


@pytest.mark.parametrize("problem", ["hash", "path"])
async def test_invalid_approved_archive_is_never_pushed(settings, store, db_path, remote, problem):
    bare, _ = remote("https://github.com/team/meta", "default")
    files = {"../unsafe": b"invalid"} if problem == "path" else FILES
    await approve(store, db_path, settings, files=files)
    if problem == "hash":
        with sqlite3.connect(db_path) as db:
            db.execute("UPDATE draft_revisions SET archive = X'FF'")
    assert await record_one(settings, RecordingQueue(store.engine))
    task = await store.task(-42, TOPIC)
    assert task.state == "FAILED"
    assert ("invalid" if problem == "path" else "hash") in task.failure.reason
    assert git(bare, "rev-list", "--count", "default") == b"2\n"
