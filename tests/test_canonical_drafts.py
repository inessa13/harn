import sqlite3
import subprocess
from time import time
from unittest.mock import Mock
from uuid import uuid4

import pytest

from harn import canonical, spec_recordings
from harn.draft_runs import DraftQueue
from harn.drafting import codex_command, worker_mounts
from harn.interfaces import RunEvent
from harn.revisions import RevisionConflict, approved_files, capture
from harn.turns import process_turn
from tests.fixtures import event, handle_draft_update, write_change
from tests.test_drafting import output
from tests.test_recording import commit, git


DELTA = "specs/shared/spec-workflow/spec.md"
SPEC = "openspec/" + DELTA
HEADER = "# Workflow Specification\n\n## Purpose\n\nDefine draft publication behavior.\n\n## Requirements\n\n"
EXTRA = "\n#### Scenario: Existing behavior\n- **WHEN** approved\n- **THEN** keep the old behavior\n"


def test_trial_archive_catches_info_only_modification(tmp_path):
    change = write_change(tmp_path / "1", 1)
    path = change / DELTA
    path.write_text(path.read_text().replace("ADDED", "MODIFIED"))
    with pytest.raises(RevisionConflict, match="trial archive.*Publish a revision.*missing canonical"):
        capture(tmp_path, 1)


async def setup_task(settings, store):
    await handle_draft_update(event(1), settings, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    root = settings.workspace_root / "1"
    (root / ".codex").mkdir(parents=True)
    (root / "repos/api").mkdir(parents=True)
    return write_change(root, 1), DraftQueue(store.engine, settings)


async def next_run(queue):
    return await queue.next_run(int(time()), 600)


async def launch(queue, runtime):
    run = await next_run(queue)
    assert run.state == "reserved"
    runtime.observe.return_value = RunEvent("missing")
    await process_turn(queue, runtime, run, queue.settings)
    return await next_run(queue)


async def finish(queue, runtime, run, session):
    runtime.observe.return_value = RunEvent("finished", output(session, '{"summary":"Reviewed"}'))
    await process_turn(queue, runtime, run, queue.settings)
    await process_turn(queue, runtime, await next_run(queue), queue.settings)


@pytest.mark.asyncio
async def test_revalidate_advanced_spec_and_resume_once(settings, store, catalog, open_store, draft_meta, db_path):
    change, queue = await setup_task(settings, store)
    path = change / DELTA
    live = HEADER + path.read_text().split("\n\n", 1)[1]
    path.write_text(path.read_text().replace("ADDED", "MODIFIED"))
    commit(draft_meta, SPEC, live.encode())
    original = git(draft_meta, "rev-parse", "HEAD").decode().strip()
    runtime, session = Mock(), str(uuid4())
    run = await next_run(queue)
    await canonical.prepare(queue, run)
    commit(draft_meta, SPEC, (live + EXTRA).encode())
    changed = git(draft_meta, "rev-parse", "HEAD").decode().strip()
    store = await open_store()
    queue = DraftQueue(store.engine, settings)
    launched = await launch(queue, runtime)
    mounted = canonical.folder(settings.workspace_root, launched)
    assert (mounted / "shared/spec-workflow/spec.md").read_text() == live
    assert any(m["Target"] == "/task/openspec/specs" and m["ReadOnly"] for m in worker_mounts(settings, run))
    await finish(queue, runtime, launched, session)
    assert not mounted.exists()
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT meta_sha FROM draft_runs WHERE run_id=?", (run.run_id,)).fetchone() == (original,)
        assert db.execute("SELECT COUNT(*) FROM draft_revisions").fetchone() == (0,)
        notice, = db.execute("SELECT reply FROM draft_events WHERE kind='correction'").fetchone()
        assert "Existing behavior" in notice and "Publish a revision" in notice and DELTA in notice
    store = await open_store()
    queue = DraftQueue(store.engine, settings)
    correction = await launch(queue, runtime)
    assert correction.resume_thread == session and "Existing behavior" in correction.input
    assert (canonical.folder(settings.workspace_root, correction) / "shared/spec-workflow/spec.md").read_text() == live + EXTRA
    path.write_text(path.read_text() + EXTRA)
    store = await open_store()
    queue = DraftQueue(store.engine, settings)
    assert await next_run(queue) == correction
    await finish(queue, runtime, correction, session)
    await process_turn(queue, runtime, correction, settings)
    assert runtime.start.call_count == 2
    assert await next_run(queue) is None
    assert (await store.task(-42, 10)).state == "WAITING_APPROVAL"
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT meta_sha,checked_sha,auto_corrected FROM draft_runs WHERE run_id=?",
                          (correction.run_id,)).fetchone() == (changed, changed, 1)
        assert db.execute("SELECT count(*) FROM draft_events WHERE kind='card'").fetchone() == (1,)
        [(data, digest)] = db.execute("SELECT archive,sha256 FROM draft_revisions").fetchall()
        assert set(approved_files(data, digest)) == {DELTA, "proposal.md", "design.md", "tasks.md"}


@pytest.mark.asyncio
async def test_project_only_and_recording_target(settings, store, catalog, draft_meta):
    change, queue = await setup_task(settings, store)
    project = change.parents[2] / "repos/api" / SPEC
    project.parent.mkdir(parents=True)
    project.write_text(HEADER + (change / DELTA).read_text().split("\n\n", 1)[1])
    git(draft_meta, "branch", "release")
    settings.meta_repo_branch = "release"
    url = str(settings.meta_repo_url)
    runtime = Mock()
    run = await launch(queue, runtime)
    prompt = codex_command(run)[-1]
    assert "ADDED" in prompt and "only in a project" in prompt
    assert not list(canonical.folder(settings.workspace_root, run).iterdir())
    settings.meta_repo_url = "https://github.com/example/other"
    settings.meta_repo_branch = "new"
    await finish(queue, runtime, run, str(uuid4()))
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("INSERT INTO draft_approvals(task_id,revision,sha256,user_id) "
                                   "SELECT task_id,revision,sha256,7 FROM draft_revisions")
        assert await spec_recordings.enqueue(conn, 1, 1, settings)
        assert (await conn.exec_driver_sql("SELECT repo_url,branch FROM spec_recordings")).one() == (url, "release")


@pytest.mark.asyncio
async def test_second_conflict_fails_manual_retry_gets_a_new_attempt(settings, store, catalog, draft_meta, db_path):
    change, queue = await setup_task(settings, store)
    path = change / DELTA
    path.write_text(path.read_text().replace("ADDED", "MODIFIED"))
    runtime, session = Mock(), str(uuid4())
    for _ in range(2):
        await finish(queue, runtime, await launch(queue, runtime), session)
    assert (await store.task(-42, 10)).state == "FAILED"
    assert await next_run(queue) is None
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM draft_events WHERE kind='card'").fetchone() == (0,)
        assert "/retry" in db.execute("SELECT reply FROM draft_events WHERE kind='failure'").fetchone()[0]
    commit(draft_meta, "openspec/specs/other/spec.md", b"Other canonical spec")
    await handle_draft_update(event(20, "/retry"), settings, store)
    retry = await launch(queue, runtime)
    assert (canonical.folder(settings.workspace_root, retry) / "other/spec.md").is_file()
    await finish(queue, runtime, retry, session)
    correction = await launch(queue, runtime)
    path.write_text(path.read_text().replace("MODIFIED", "ADDED"))
    await finish(queue, runtime, correction, session)
    assert (await store.task(-42, 10)).state == "WAITING_APPROVAL"
    assert runtime.start.call_count == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["git", "timeout", "invalid-report"])
async def test_infrastructure_failure_never_corrects(settings, store, catalog, draft_meta, monkeypatch, failure):
    _, queue = await setup_task(settings, store)
    runtime = Mock()
    if failure == "git":
        settings.meta_repo_branch = "absent"
    run = await launch(queue, runtime)
    if failure == "git":
        runtime.create.assert_not_called()
        assert "meta-repository" in (await store.task(-42, 10)).failure.reason
        await process_turn(queue, runtime, run, settings)
    else:
        failed = Mock(side_effect=subprocess.TimeoutExpired("openspec", 60) if failure == "timeout" else None,
                      return_value=subprocess.CompletedProcess([], 1, "invalid", ""))
        monkeypatch.setattr("harn.revisions.subprocess.run", failed)
        await finish(queue, runtime, run, str(uuid4()))
    assert (await store.task(-42, 10)).state == "FAILED"
    assert await next_run(queue) is None
    async with store.engine.connect() as conn:
        assert (await conn.exec_driver_sql("SELECT COUNT(*) FROM draft_runs")).scalar_one() == 1
