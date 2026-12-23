import sqlite3
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zipfile import ZipFile

import pytest

from harn import finalization, finalization_runs
from harn.finalization_specs import Archive
from harn.git_urls import Repository
from harn.interfaces import Blocked, Inspection, PullRequest, PullState
from harn.recording import RecordingError, RecordingRepository
from harn.telegram import handle_update
from tests.fixtures import event
from tests.test_artifact_deletion import seed_task, workspace
from tests.test_publication import Remotes, verified
from tests.test_recording import TASK_PATH, TOPIC, commit, git, remote


pytestmark = pytest.mark.asyncio
META = "https://github.com/team/meta"
STAMP = 1797984000
BASE_SPEC = "openspec/specs/group/example/spec.md"


def requirement(name, description):
    return f"### Requirement: {name}\n\nThe system SHALL {description}.\n\n#### Scenario: Example\n- **WHEN** checked\n- **THEN** it works\n"


CANONICAL = ("# example Specification\n\n## Purpose\n\nAn example of specification synchronization.\n\n## Requirements\n\n"
             + "\n".join(requirement(name, "retain " + name) for name in ("Preserve", "Modify", "Remove", "Rename")))
DELTA = ("## ADDED Requirements\n\n" + requirement("Add", "add something")
         + "\n## MODIFIED Requirements\n\n" + requirement("Modify", "change the retained text")
         + "\n## REMOVED Requirements\n\n### Requirement: Remove\n\n**Reason**: Obsolete.\n"
         "**Migration**: Use the new requirement.\n"
         "\n## RENAMED Requirements\n\n- FROM: `### Requirement: Rename`\n- TO: `### Requirement: Renamed`\n")
FILES = {"proposal.md": b"## Why\n\nUpdate the example.\n\n## What Changes\n\n- Update example.\n",
         "design.md": b"# Design\n\nExample.\n", "tasks.md": b"## 1. Tasks\n\n- [ ] Example\n",
         "specs/group/example/spec.md": DELTA.encode()}


def seed_meta(remote):
    bare, checkout = remote(META, "develop")
    git(checkout, "checkout", "-b", "develop")
    commit(checkout, BASE_SPEC, CANONICAL.encode())
    for path, data in FILES.items():
        commit(checkout, f"{TASK_PATH}/{path}", data)
    git(checkout, "push", str(bare), "develop")
    head = git(checkout, "rev-parse", "HEAD").decode().strip()
    return bare, checkout, head


async def make_archive(root, recording):
    repo = RecordingRepository(root, 3, META, FILES)
    await repo.initialize()
    return Archive(repo, 3, STAMP, recording)


async def test_meta_sync_reconciles_lost_push_and_proves_prior_archive(remote, monkeypatch):
    bare, checkout, recording = seed_meta(remote)
    saved = AsyncMock()
    with TemporaryDirectory() as root:
        archive = await make_archive(Path(root), recording)
        push = archive.repo.push

        async def lost(*args):
            await push(*args)
            raise RecordingError("Connection interrupted after push.")

        monkeypatch.setattr(archive.repo, "push", lost)
        candidate = await archive.publish("develop", None, None, saved)
    assert saved.await_args.args == (recording, candidate)
    assert git(bare, "rev-parse", "develop").decode().strip() == candidate
    spec = git(bare, "show", f"{candidate}:{BASE_SPEC}").decode()
    assert all(name in spec for name in ("Requirement: Preserve", "Requirement: Renamed", "Requirement: Add",
                                         "change the retained text"))
    assert "Requirement: Remove\n" not in spec
    assert "Requirement: Rename\n" not in spec
    assert git(bare, "ls-tree", candidate, "--", TASK_PATH) == b""
    for path, data in FILES.items():
        assert git(bare, "show", f"{candidate}:{archive.destination}/{path}") == data
    assert git(bare, "show", f"{candidate}:keep.txt") == b"Preserve me\n"
    git(checkout, "fetch", str(bare), "develop")
    git(checkout, "merge", "--ff-only", "FETCH_HEAD")
    commit(checkout, "unrelated.txt", b"Later update\n")
    git(checkout, "push", str(bare), "develop")
    saved.reset_mock()
    with TemporaryDirectory() as root:
        archive = await make_archive(Path(root), recording)
        assert await archive.publish("develop", recording, candidate, saved) == candidate
        assert await archive.publish("develop", None, None, saved) == candidate
    saved.assert_not_awaited()


@pytest.mark.parametrize("change", ["advance", "compatible", "refuse", "collision", "incompatible"])
async def test_meta_push_does_not_discard_on_conflict(remote, monkeypatch, change):
    bare, checkout, recording = seed_meta(remote)
    saved = AsyncMock()
    with TemporaryDirectory() as root:
        archive = await make_archive(Path(root), recording)
        if change == "collision":
            commit(checkout, f"{archive.destination}/proposal.md", b"Other archive\n")
            git(checkout, "push", str(bare), "develop")
            with pytest.raises(Blocked, match="archive path"):
                await archive.publish("develop", None, None, saved)
            saved.assert_not_awaited()
        elif change == "refuse":
            hook = bare / "hooks/pre-receive"
            hook.write_text("#!/bin/sh\nexit 1\n")
            hook.chmod(0o700)
            with pytest.raises(RecordingError, match="Could not push"):
                await archive.publish("develop", None, None, saved)
            saved.assert_awaited_once()
        else:
            push = archive.repo.push

            async def advance(*args):
                if saved.await_count == 1:
                    path = BASE_SPEC if change in {"compatible", "incompatible"} else "unrelated.txt"
                    data = (CANONICAL.replace("retain Preserve", "retain independent content").encode()
                            if change == "compatible" else b"Parallel update\n")
                    commit(checkout, path, data)
                    git(checkout, "push", str(bare), "develop")
                await push(*args)

            monkeypatch.setattr(archive.repo, "push", advance)
            if change in {"advance", "compatible"}:
                candidate = await archive.publish("develop", None, None, saved)
                assert saved.await_count == 2
                if change == "compatible":
                    assert b"retain independent content" in git(bare, "show", f"{candidate}:{BASE_SPEC}")
                else:
                    assert git(bare, "show", f"{candidate}:unrelated.txt") == b"Parallel update\n"
                return
            with pytest.raises(Blocked, match="advanced"):
                await archive.publish("develop", None, None, saved)
    assert git(bare, "show", f"develop:{TASK_PATH}/proposal.md") == FILES["proposal.md"]


@pytest.mark.parametrize("operation", ["delete", "missing", "race", "lost_response"])
async def test_product_branch_cleanup_uses_atomic_lease(settings, remote, monkeypatch, operation):
    bare, checkout = remote(META, "develop")
    source = "ai/task-3"
    ref = "refs/heads/" + source
    if operation != "missing":
        git(checkout, "push", str(bare), "HEAD:" + ref)
    head = git(checkout, "rev-parse", "HEAD").decode().strip()
    merge = "a" * 40
    repository = Repository.parse(META)
    pr = PullRequest(repository, source, "master", 4, META + "/pull/4", PullState.MERGED, head, "")
    api = SimpleNamespace(inspect_pull=AsyncMock(return_value=Inspection(pr, merge, merge, False, merge)),
                          parents=AsyncMock(return_value=["b" * 40, head]), ancestor=AsyncMock(return_value=True))
    monkeypatch.setattr(finalization, "provider_for", lambda *_: api)
    project = SimpleNamespace(repository=META, source=source, target="master", publication_target="develop",
                              pr_number=4, pr_url=pr.url, sha=head, merge_sha=merge, broken=False)
    push = finalization.push_verified

    def write(*args, **kwargs):
        if operation == "race":
            commit(checkout, "advance", b"A new branch tip\n")
            git(checkout, "push", str(bare), "HEAD:" + ref)
        push(*args, **kwargs)
        if operation == "lost_response":
            raise finalization.WorkspaceError("Lost response")

    wrapped = Mock(side_effect=write)
    monkeypatch.setattr(finalization, "push_verified", wrapped)
    if operation == "race":
        with pytest.raises(Blocked, match="moved during cleanup"):
            await finalization.clean_branch(settings, 3, project)
        assert git(bare, "rev-parse", ref) == git(checkout, "rev-parse", "HEAD")
    else:
        result = await finalization.clean_branch(settings, 3, project)
        assert ("already absent" if operation == "missing" else "removed") in result
        assert git(bare, "for-each-ref", ref) == b""
        assert wrapped.call_count == (0 if operation == "missing" else 1)
    api.parents.assert_awaited_once_with(merge)


async def test_workspace_waits_for_remote_and_runtime(store, settings, db_path, workspace, monkeypatch):
    seed_task(db_path, "DONE")
    async with store.engine.begin() as conn:
        await finalization_runs.enqueue(conn, 3, "branch:api", "branch", {})
        await finalization_runs.enqueue(conn, 3, "spec", "spec", {})
        await finalization_runs.enqueue(conn, 3, "workspace", "workspace", {})
    clean_branch = AsyncMock(side_effect=Blocked("Ref moved."))
    sync = AsyncMock(return_value="Synced and archived.")
    runtime = AsyncMock(return_value="Runtime still active.")
    monkeypatch.setattr(finalization, "clean_branch", clean_branch)
    monkeypatch.setattr(finalization, "sync_specs", sync)
    monkeypatch.setattr(finalization, "runtime_blocker", runtime)
    assert await finalization.finalize_one(settings, store)
    assert await finalization.finalize_one(settings, store)
    assert not await finalization.finalize_one(settings, store)
    assert workspace.exists()
    runtime.assert_not_awaited()
    clean_branch.side_effect = None
    clean_branch.return_value = "Removed the merged branch."
    async with store.engine.begin() as conn:
        await finalization_runs.retry(conn, 3)
    assert await finalization.finalize_one(settings, store)
    assert await finalization.finalize_one(settings, store)
    assert workspace.exists()
    assert not await finalization.finalize_one(settings, store)
    runtime.return_value = None
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE finalization_steps SET next_at=0 WHERE kind='workspace'")
    assert await finalization.finalize_one(settings, store)
    assert not workspace.exists()
    assert not await finalization.finalize_one(settings, store)
    sync.assert_awaited_once()
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT state FROM tasks WHERE id=3").fetchone() == ("DONE",)
        assert db.execute("SELECT DISTINCT state FROM finalization_steps").fetchall() == [("done",)]


async def test_sync_uses_exact_recording_of_published_implementation(store, settings, tmp_path, remote):
    bare, _, recording = seed_meta(remote)
    await verified(settings, store, tmp_path, changed=("api",))
    buffer = BytesIO()
    with ZipFile(buffer, "w") as snapshot:
        for path, data in FILES.items():
            snapshot.writestr(path, data)
    payload = buffer.getvalue()
    digest = sha256(payload).hexdigest()
    link = META + "/commit/" + recording
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE draft_revisions SET archive=?,sha256=?", (payload, digest))
        await conn.exec_driver_sql("UPDATE draft_approvals SET sha256=?", (digest,))
        await conn.exec_driver_sql("UPDATE draft_runs SET sha256=?,spec_commit=? WHERE stage='IMPLEMENTING'",
                                   (digest, recording))
        await conn.exec_driver_sql("UPDATE verification_requests SET sha256=?,spec_commit=?", (digest, recording))
        await conn.exec_driver_sql("UPDATE spec_recordings SET commit_sha=?,commit_url=?,branch='develop'",
                                   (recording, link))
    await Remotes().run(store)
    async with store.engine.begin() as conn:
        implementation = (await conn.exec_driver_sql("SELECT implementation_id FROM publication_batches")).scalar_one()
        await finalization_runs.enqueue(conn, 3, "spec", "spec", {
            "implementation": implementation, "approval": link, "stamp": STAMP,
        })
    settings.meta_repo_branch = "default"
    assert await finalization.finalize_one(settings, store)
    async with store.engine.connect() as conn:
        state, detail = (await conn.exec_driver_sql("SELECT state,detail FROM finalization_steps")).one()
    assert state == "done"
    assert f"{META}/commit/" in detail
    assert b"Requirement: Renamed" in git(bare, "show", f"develop:{BASE_SPEC}")
    assert git(bare, "ls-tree", "default", "--", "openspec") == b""


async def test_no_change_task_does_not_finalize(store, settings, tmp_path):
    await verified(settings, store, tmp_path, changed=())
    assert (await store.task(-42, TOPIC)).state == "DONE"
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE spec_recordings SET branch='develop'")
    await handle_update(event(500, "/delete", thread_id=TOPIC), settings, store)
    async with store.engine.connect() as conn:
        assert (await conn.exec_driver_sql("SELECT count(*) FROM finalization_steps")).scalar_one() == 0
        assert (await conn.exec_driver_sql("SELECT count(*) FROM artifact_prompts")).scalar_one() == 1
    assert not await finalization.finalize_one(settings, store)
