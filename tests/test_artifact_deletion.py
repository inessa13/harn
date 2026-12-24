import asyncio
import sqlite3
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from docker.errors import DockerException

from harn import artifact_deletion, artifact_runs
from harn.artifact_deletion import cleanup_one, remove_workspace, runtime_blocker
from harn.recording import RecordingError, RecordingRepository, record_one
from harn.spec_recordings import RecordingQueue
from harn.telegram import deliver_one, handle_update
from tests.fixtures import approval_event, event
from tests.test_recording import TASK_PATH, TOPIC, approve, commit, git, remote, seed_review


pytestmark = pytest.mark.asyncio
REPO = "https://github.com/team/meta"
REAL_RUNTIME_CHECK = artifact_deletion.running_runtime


@pytest.fixture
def workspace(settings, tmp_path, monkeypatch):
    settings.workspace_root = tmp_path / "workspaces"
    settings.host_workspace_root = settings.workspace_root
    target = settings.workspace_root / "3"
    target.mkdir(parents=True)
    (target / "draft.txt").write_text("Unpublished")
    monkeypatch.setattr(artifact_deletion, "running_runtime", Mock(return_value=False))
    return target


def seed_task(db_path, state, stage="PREPARING"):
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            INSERT INTO tasks(id,chat_id,thread_id,user_id,state,description,projects,latest_failure)
            VALUES (3,-42,?,7,?,'Cleanup fixture','{}',json_object('stage',?,'reason','Test failure'))
            ON CONFLICT(id) DO UPDATE SET state=excluded.state,latest_failure=excluded.latest_failure
        """, (TOPIC, state, stage))


def read(db_path, statement):
    with sqlite3.connect(db_path) as conn:
        return conn.execute(statement).fetchall()


async def offer(settings, store, bot, update_id=100):
    while await deliver_one(bot, store):
        pass
    await handle_update(event(update_id, "/delete@harnBOT", thread_id=TOPIC), settings, store, bot)
    assert await deliver_one(bot, store)
    outgoing = bot.send_message.await_args.kwargs
    return outgoing["reply_markup"].inline_keyboard[0][0].callback_data


async def accept(settings, store, bot, token, update_id=101, **kwargs):
    update = approval_event(update_id, token, message_id=kwargs.pop("message_id", 800), topic=kwargs.pop("topic", TOPIC), **kwargs)
    await handle_update(update, settings, store, bot)
    return bot.answer_callback_query.await_args.kwargs["text"]


@pytest.mark.parametrize(("text", "fields", "reply"), [
    ("/delete", {"thread_id": None, "is_topic": False}, "Open a dedicated topic"),
    ("/delete", {"thread_id": 999}, "No task is registered"),
    ("/delete", {"user_id": 8}, None),
    ("/delete", {"chat_id": -43}, None),
    ("/delete@OtherBot", {}, None),
])
async def test_request_scope(store, settings, bot, db_path, text, fields, reply):
    seed_task(db_path, "DONE")
    await handle_update(event(100, text, **({"thread_id": TOPIC} | fields)), settings, store, bot)
    queued = await store.next_reply(int(time()))
    assert (queued.text.startswith(reply) if reply else queued is None)
    assert read(db_path, "SELECT * FROM artifact_prompts") == []


@pytest.mark.parametrize("state", ["WAITING_APPROVAL", "RECORDING_SPEC", "IMPLEMENTING", "NEW"])
async def test_ineligible_state(store, settings, bot, db_path, workspace, state):
    seed_task(db_path, state)
    await handle_update(event(100, "/delete", thread_id=TOPIC), settings, store, bot)
    assert (await store.next_reply(int(time()))).text.startswith(artifact_runs.BUSY + " Use /decline")
    assert workspace.exists()


@pytest.mark.parametrize("state", ["DONE", "FAILED"])
async def test_confirm_and_clean_local_only(store, open_store, settings, db_path, bot, workspace, state):
    settings.allowed_user_ids = [7, 8]
    seed_task(db_path, state)
    neighbor = workspace.with_name("4")
    neighbor.mkdir()
    (workspace / "external").symlink_to(neighbor, target_is_directory=True)
    token = await offer(settings, store, bot)
    assert "None recorded" in bot.send_message.await_args.kwargs["text"]
    assert await accept(settings, store, bot, token, actor=8) == artifact_runs.UNAVAILABLE
    assert await accept(settings, store, bot, token, message_id=801) == artifact_runs.UNAVAILABLE
    assert await accept(settings, store, bot, token, topic=999) == artifact_runs.UNAVAILABLE
    settings.allowed_user_ids = [8]
    assert await accept(settings, store, bot, token) == "This action is unavailable."
    settings.allowed_user_ids = [7, 8]
    assert await accept(settings, store, bot, token) == "Artifact cleanup queued."
    assert await accept(settings, store, bot, token) == artifact_runs.UNAVAILABLE
    await handle_update(event(102, "/retry", thread_id=TOPIC), settings, store, bot)
    assert read(db_path, "SELECT reply FROM processed_updates WHERE update_id=102")[0][0].startswith("Task execution cannot")
    assert workspace.exists()
    restarted = await open_store()
    assert await cleanup_one(settings, restarted)
    assert not workspace.exists() and neighbor.is_dir()
    assert not await cleanup_one(settings, restarted)
    task = await restarted.task(settings.chat_id, TOPIC)
    assert (task.id, task.state, task.artifact_state) == (3, "DONE", "complete")
    assert "skipped (no saved recordings)" in task.artifact_details
    assert read(db_path, "SELECT count(*) FROM artifact_events") == [(1,)]
    await handle_update(event(103, "/delete", thread_id=TOPIC), settings, restarted, bot)
    reply, markup = read(db_path, "SELECT reply,markup FROM processed_updates WHERE update_id=103")[0]
    assert reply.startswith("Task #3 artifact cleanup: complete.") and "permanently" in reply
    assert "Delete topic" in markup
    while await deliver_one(bot, restarted):
        pass
    assert "Artifact cleanup: complete" in bot.send_message.await_args.kwargs["text"]


@pytest.mark.parametrize("stage", ["PREPARING", "RECORDING_SPEC"])
async def test_confirmation_expiry_targets_and_retry_race(settings, store, bot, db_path, workspace, monkeypatch, stage):
    if stage == "RECORDING_SPEC":
        seed_review(db_path, legacy=True)
    seed_task(db_path, "FAILED", stage)
    token = await offer(settings, store, bot)
    with monkeypatch.context() as patched:
        patched.setattr(artifact_runs, "time", lambda: time() + 601)
        assert await accept(settings, store, bot, token) == artifact_runs.UNAVAILABLE
    token = await offer(settings, store, bot, 102)
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO spec_recordings(task_id,revision,repo_url,branch,candidate_sha) VALUES (3,2,?,'explicit',?)",
                     (REPO, "a" * 40))
    assert "targets changed" in await accept(settings, store, bot, token, 103)
    token = await offer(settings, store, bot, 104)
    started, resume = asyncio.Event(), asyncio.Event()

    async def runtime_check(settings, task_id):
        started.set()
        await resume.wait()

    monkeypatch.setattr("harn.telegram.runtime_blocker", runtime_check)
    confirming = asyncio.create_task(accept(settings, store, bot, token, 105))
    await started.wait()
    await handle_update(event(106, "/retry", thread_id=TOPIC), settings, store, bot)
    resume.set()
    assert await confirming == artifact_runs.BUSY
    assert (await store.task(settings.chat_id, TOPIC)).state == stage
    assert workspace.exists() and not await cleanup_one(settings, store)


async def test_runtime_and_queued_work_block_confirmation(settings, store, bot, db_path, workspace, monkeypatch):
    seed_task(db_path, "FAILED")
    token = await offer(settings, store, bot)
    live = SimpleNamespace(attrs={"State": "paused", "Mounts": [{"Type": "bind", "Source": str(workspace / "repos")}]})
    unrelated = SimpleNamespace(attrs={"State": "running", "Mounts": [{"Type": "bind", "Source": str(workspace.with_name("30"))}]})
    with monkeypatch.context() as patched:
        patched.setattr(artifact_deletion, "running_runtime", REAL_RUNTIME_CHECK)
        client = Mock()
        client.containers.list.return_value = [unrelated, live]
        patched.setattr(artifact_deletion.docker, "from_env", Mock(return_value=client))
        assert "live runtime" in await accept(settings, store, bot, token)
        client.containers.list.return_value = [unrelated]
        assert await runtime_blocker(settings, 3) is None
        client.containers.list.side_effect = DockerException()
        assert "Docker access" in await runtime_blocker(settings, 3)
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO draft_runs(run_id,task_id,input,state) VALUES ('queued',3,'','queued')")
    assert await accept(settings, store, bot, token) == artifact_runs.BUSY
    assert workspace.exists() and not await cleanup_one(settings, store)


async def test_unsafe_workspace_and_already_absent_retry(settings, store, bot, db_path, workspace, tmp_path, monkeypatch):
    seed_task(db_path, "DONE")
    external = tmp_path / "external"
    workspace.rename(external)
    workspace.symlink_to(external, target_is_directory=True)
    assert await accept(settings, store, bot, await offer(settings, store, bot)) == "Artifact cleanup queued."
    assert await cleanup_one(settings, store)
    assert read(db_path, "SELECT state FROM artifact_jobs") == [("failed",)]
    assert (external / "draft.txt").exists()
    workspace.unlink()
    assert await accept(settings, store, bot, await offer(settings, store, bot, 102), 103) == "Artifact cleanup queued."
    assert await cleanup_one(settings, store)
    assert read(db_path, "SELECT state FROM artifact_jobs") == [("done",)]
    workspace.mkdir()
    monkeypatch.setattr(artifact_deletion, "mount_id",
                        Mock(side_effect=["parent mount", "task mounted elsewhere"]))
    with pytest.raises(OSError, match="mount boundary"):
        remove_workspace(workspace.parent, 3)
    assert workspace.exists()


async def recorded_task(settings, store, db_path, remote, *, branch="explicit"):
    bare, checkout = remote(REPO, branch)
    await approve(store, db_path, settings)
    assert await record_one(settings, RecordingQueue(store.engine))
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE tasks SET state='DONE' WHERE id=3")
        conn.execute("UPDATE draft_runs SET state='completed',cleaned=1 WHERE task_id=3")
    sha = git(bare, "rev-parse", branch).decode().strip()
    assert git(bare, "ls-tree", sha, "--", TASK_PATH)
    return bare, checkout, sha


async def test_recording_deletion_resumes_uncertain_push(settings, store, open_store, bot, db_path, workspace, remote, monkeypatch):
    bare, _, recorded = await recorded_task(settings, store, db_path, remote)
    settings.meta_repo_url = "https://github.com/changed/settings"
    settings.meta_repo_branch = "different"
    assert await accept(settings, store, bot, await offer(settings, store, bot)) == "Artifact cleanup queued."
    assert f"{REPO} · explicit" in bot.send_message.await_args.kwargs["text"]
    original_push = RecordingRepository.push

    async def interrupt_after_push(repo, *args):
        await original_push(repo, *args)
        raise asyncio.CancelledError()

    with monkeypatch.context() as patched:
        patched.setattr(RecordingRepository, "push", interrupt_after_push)
        with pytest.raises(asyncio.CancelledError):
            await cleanup_one(settings, store)
    assert workspace.exists()
    tip = git(bare, "rev-parse", "explicit")
    assert git(bare, "rev-parse", "explicit^").decode().strip() == recorded
    assert git(bare, "ls-tree", "explicit", "--", TASK_PATH) == b""
    assert git(bare, "ls-tree", recorded, "--", TASK_PATH)
    assert git(bare, "show", "explicit:keep.txt") == b"Preserve me\n"
    monkeypatch.setattr(RecordingRepository, "push", AsyncMock(side_effect=AssertionError("Must not push twice")))
    reopened = await open_store()
    assert await cleanup_one(settings, reopened)
    assert git(bare, "rev-parse", "explicit") == tip
    task = await reopened.task(settings.chat_id, TOPIC)
    assert recorded == task.spec_commit
    sha = tip.decode().strip()
    assert sha[:7] in task.artifact_details and sha not in task.artifact_details
    assert task.artifact_links == [(f"View deletion commit {sha[:7]}", f"{REPO}/commit/{sha}")]
    assert not workspace.exists()


async def test_multiple_targets_retry_only_incomplete_steps(settings, store, bot, db_path, workspace, remote, monkeypatch):
    bare, _, recorded = await recorded_task(settings, store, db_path, remote)
    git(bare, "update-ref", "refs/heads/default", recorded)
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            INSERT INTO spec_recordings(task_id,revision,repo_url,branch,candidate_sha) VALUES (3,2,?,'default',?)
        """, (REPO, recorded))
    original_push = RecordingRepository.push

    async def deny_explicit(repo, ref, *args):
        if ref == "refs/heads/explicit":
            raise RecordingError("Branch protection denied the update.")
        await original_push(repo, ref, *args)

    assert await accept(settings, store, bot, await offer(settings, store, bot)) == "Artifact cleanup queued."
    with monkeypatch.context() as patched:
        patched.setattr(RecordingRepository, "push", deny_explicit)
        assert await cleanup_one(settings, store)
    first_tip = git(bare, "rev-parse", "default")
    assert git(bare, "ls-tree", "default", "--", TASK_PATH) == b""
    assert git(bare, "ls-tree", "explicit", "--", TASK_PATH)
    assert workspace.exists()
    assert await accept(settings, store, bot, await offer(settings, store, bot, 102), 103) == "Artifact cleanup queued."
    assert await cleanup_one(settings, store)
    assert git(bare, "rev-parse", "default") == first_tip
    assert git(bare, "ls-tree", "explicit", "--", TASK_PATH) == b""
    assert not workspace.exists()


async def test_resume_after_local_removal_before_outcome(settings, store, open_store, db_path, bot, workspace, monkeypatch):
    seed_task(db_path, "DONE")
    assert await accept(settings, store, bot, await offer(settings, store, bot)) == "Artifact cleanup queued."
    with monkeypatch.context() as patched:
        patched.setattr(artifact_runs, "finish", AsyncMock(side_effect=asyncio.CancelledError))
        with pytest.raises(asyncio.CancelledError):
            await cleanup_one(settings, store)
    assert not workspace.exists()
    reopened = await open_store()
    assert await cleanup_one(settings, reopened)
    assert (await reopened.task(settings.chat_id, TOPIC)).artifact_state == "complete"


@pytest.mark.parametrize("mode", ["advance", "conflict", "denied", "absent"])
async def test_remote_conflict_and_recovery(settings, store, bot, db_path, workspace, remote, monkeypatch, mode):
    bare, checkout, recorded = await recorded_task(settings, store, db_path, remote)
    git(checkout, "fetch", str(bare), "explicit")
    git(checkout, "checkout", "-B", "explicit", "FETCH_HEAD")
    if mode == "conflict":
        commit(checkout, f"{TASK_PATH}/proposal.md", b"A manual edit\n")
    elif mode == "absent":
        git(checkout, "rm", "-rf", TASK_PATH)
        git(checkout, "commit", "-qm", "Remove elsewhere")
    if mode in {"conflict", "absent"}:
        git(checkout, "push", str(bare), "explicit")
    tip_before = git(bare, "rev-parse", "explicit")
    assert await accept(settings, store, bot, await offer(settings, store, bot)) == "Artifact cleanup queued."
    original_push = RecordingRepository.push

    async def advance(repo, ref, parent, candidate):
        if parent == recorded:
            commit(checkout, "openspec/changes/task-30/proposal.md", b"Keep other task\n")
            git(checkout, "push", str(bare), "explicit")
        await original_push(repo, ref, parent, candidate)

    with monkeypatch.context() as patched:
        if mode == "advance":
            patched.setattr(RecordingRepository, "push", advance)
        elif mode == "denied":
            patched.setattr(RecordingRepository, "push", AsyncMock(side_effect=RecordingError("Git write access denied.")))
        elif mode in {"absent", "conflict"}:
            patched.setattr(RecordingRepository, "push", AsyncMock(side_effect=AssertionError("Unexpected push")))
        assert await cleanup_one(settings, store)
    if mode in {"conflict", "denied"}:
        assert workspace.exists()
        assert git(bare, "rev-parse", "explicit") == tip_before
        details = (await store.task(settings.chat_id, TOPIC)).artifact_details
        assert ("differs from" if mode == "conflict" else "write access denied") in details
        assert "retry incomplete cleanup" in details
        if mode == "denied":
            assert await accept(settings, store, bot, await offer(settings, store, bot, 102), 103) == "Artifact cleanup queued."
            assert await cleanup_one(settings, store)
            assert not workspace.exists()
    else:
        assert not workspace.exists()
        assert git(bare, "ls-tree", "explicit", "--", TASK_PATH) == b""
        if mode == "absent":
            assert git(bare, "rev-parse", "explicit") == tip_before
        else:
            assert git(bare, "show", "explicit:openspec/changes/task-30/proposal.md") == b"Keep other task\n"
