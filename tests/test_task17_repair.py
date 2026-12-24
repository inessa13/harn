"""Replay the approved selfmeta recording against a disposable Git remote."""

import hashlib
import os
import subprocess
from io import BytesIO
from pathlib import Path
from time import time
from unittest.mock import AsyncMock
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from harn import finalization, finalization_runs, spec_repair_agent, spec_repair_files, spec_repair_runs
from harn.intake import IncomingMessage
from harn.spec_blocks import operations, requirements
from harn.storage import PendingReply
from tests.test_finalization import META, STAMP, worker_result
from tests.test_recording import TOPIC, git, remote


HEAD = "fab3eda978e3da7c7f3cc115883cc12c22fdb5b1"
ACTIVE = "openspec/changes/task-17"
SOURCE = Path(os.getenv("HARN_TEST_SELFMETA", Path(__file__).resolve().parents[2] / "selfmeta")).resolve()


def approved_zip(bare):
    files = git(bare, "ls-tree", "-r", "--name-only", HEAD, "--", ACTIVE).decode().splitlines()
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for path in sorted(files):
            info = ZipInfo(path.removeprefix(ACTIVE + "/"))
            archive.writestr(info, git(bare, "show", f"{HEAD}:{path}"), compress_type=ZIP_DEFLATED)
    data = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    assert digest.encode() in git(bare, "show", "-s", "--format=%B", HEAD)
    return data, digest


async def seed(conn, data, digest):
    await conn.exec_driver_sql("""
        INSERT INTO tasks(id,chat_id,thread_id,user_id,state,description,projects)
        VALUES(17,-42,?,7,'RELEASED','Task 17','{}')
    """, (TOPIC,))
    await conn.exec_driver_sql("INSERT INTO draft_sessions(task_id) VALUES(17)")
    await conn.exec_driver_sql("""
        INSERT INTO draft_runs(run_id,task_id,input,state,stage,revision,sha256,spec_commit,cleaned)
        VALUES('draft',17,'','completed','SPEC_DRAFTING',NULL,NULL,NULL,1),
              ('impl',17,'','completed','IMPLEMENTING',1,?,?,1)
    """, (digest, HEAD))
    await conn.exec_driver_sql("INSERT INTO draft_revisions VALUES(17,1,'draft','Approved',?,?,'key')",
                               (data, digest))
    await conn.exec_driver_sql("INSERT INTO draft_approvals(task_id,revision,sha256,user_id) VALUES(17,1,?,7)",
                               (digest,))
    await conn.exec_driver_sql("""
        INSERT INTO spec_recordings(task_id,revision,repo_url,branch,commit_sha,commit_url)
        VALUES(17,1,?,'replay',?,'link')
    """, (META, HEAD))
    await conn.exec_driver_sql("INSERT INTO verification_requests VALUES('impl',17,1,?,?,'passed')", (digest, HEAD))
    await conn.exec_driver_sql("""
        INSERT INTO publication_batches(task_id,implementation_id,approval,state) VALUES(17,'impl','link','done')
    """)
    await finalization_runs.enqueue(conn, 17, "spec", "spec", {
        "stamp": STAMP, "approval": "link", "implementation": "impl",
    })
    await finalization_runs.enqueue(conn, 17, "workspace", "workspace", {})


@pytest.mark.asyncio
@pytest.mark.skipif(not SOURCE.is_dir(), reason="set HARN_TEST_SELFMETA to a local selfmeta clone")
async def test_repair_approved_task_17(settings, tmp_path, store, open_store, remote, monkeypatch):
    assert subprocess.check_output(["openspec", "--version"], text=True).strip() == "2.4.1"
    bare, _ = remote(META, "replay")
    git(bare, "fetch", "--no-tags", str(SOURCE), HEAD + ":refs/heads/replay")
    data, digest = approved_zip(bare)
    settings.workspace_root = tmp_path / "workspaces"
    task = settings.workspace_root / "17"
    task.mkdir(parents=True)
    monkeypatch.setattr(finalization, "runtime_blocker", AsyncMock(return_value=None))
    async with store.engine.begin() as conn:
        await seed(conn, data, digest)
    assert await finalization.finalize_one(settings, store)
    async with store.engine.connect() as conn:
        offer = await spec_repair_runs.latest(conn, 17)
        notice = (await conn.exec_driver_sql("SELECT id,reply,markup FROM release_events")).one()
    assert offer.state == "offered" and offer.head == HEAD
    assert "Repair specs with Codex" in notice.markup
    await store.finish_delivery(PendingReply(notice.id, -42, TOPIC, notice.reply, "release", notice.markup), 800, 1)
    # Reopen with the pre-upgrade draft schema and an already delivered button.
    async with store.engine.begin() as conn:
        for column in ("meta_url", "meta_branch", "meta_sha", "meta_files", "checked_sha", "auto_corrected"):
            await conn.exec_driver_sql(f"ALTER TABLE draft_runs DROP COLUMN {column}")
    await store.engine.dispose()
    store = await open_store()
    async with store.engine.connect() as conn:
        assert (await conn.exec_driver_sql("PRAGMA integrity_check")).scalar_one() == "ok"
        assert (await conn.exec_driver_sql("SELECT sha256 FROM draft_approvals")).scalar_one() == digest
        assert (await spec_repair_runs.latest(conn, 17)).token == offer.token
    message = IncomingMessage(701, -42, TOPIC, 7, "")
    assert await spec_repair_runs.callback(settings, store, message, 800, "specrepair:start:" + offer.token) == (
        "Spec repair requested."
    )
    assert await finalization.finalize_one(settings, store)
    turn = await spec_repair_agent.next_turn(store.engine, int(time()), 600)
    assert turn.input.count("missing canonical requirement") == 16
    assert turn.input.count("omitted scenarios:") == 2
    folder = spec_repair_files.workspace(settings, offer.token)
    assert (folder / "inputs/live/openspec/specs/task-intake/spec.md").is_file()
    assert not (folder / "canonical/openspec/specs/task-intake").exists()
    assert not (folder / "inputs/live/openspec/changes").exists()
    await worker_result(store, turn, {"summary": "Reviewed the staged canonical inputs."})
    assert await finalization.finalize_one(settings, store)
    head = git(bare, "rev-parse", "replay").decode().strip()
    assert git(bare, "rev-parse", head + "^").decode().strip() == HEAD
    assert not git(bare, "ls-tree", head, "--", ACTIVE)
    destination = "openspec/changes/archive/2026-12-23-task-17"
    assert git(bare, "rev-parse", f"{head}:{destination}") == git(bare, "rev-parse", f"{HEAD}:{ACTIVE}")
    missing = 0
    with ZipFile(BytesIO(data)) as archive:
        deltas = [name for name in archive.namelist() if name.endswith("/spec.md")]
        assert len(deltas) == 6
        for delta in deltas:
            path = "openspec/" + delta
            before = git(bare, "show", f"{HEAD}:{path}") if git(bare, "ls-tree", HEAD, "--", path) else None
            after = git(bare, "show", f"{head}:{path}")
            for kind in ("MODIFIED", "ADDED"):
                for name, block in operations(archive.read(delta), kind):
                    assert block.encode() in after
                    if kind == "MODIFIED" and name.casefold() not in dict(requirements(before)):
                        missing += 1
    assert missing == 16
    path = "openspec/specs/specification-drafting/spec.md"
    live = git(bare, "show", f"{HEAD}:{path}")
    synced = git(bare, "show", f"{head}:{path}")
    for scenario in (b"A member requests an edit after turning ask mode off", b"Approval races with acceptance of a question"):
        header = b"#### Scenario: " + scenario
        block = live[live.index(header):].split(b"\n###", 1)[0].rstrip()
        assert synced.count(header) == synced.count(block) == 1
    assert await finalization.finalize_one(settings, store) and not folder.exists()
    assert await finalization.finalize_one(settings, store) and not task.exists()
    async with store.engine.connect() as conn:
        assert (await conn.exec_driver_sql("SELECT state FROM tasks")).scalar_one() == "DONE"
        assert (await conn.exec_driver_sql("SELECT archive,sha256 FROM draft_revisions")).one() == (data, digest)
        assert (await spec_repair_runs.latest(conn, 17)).state == "done"
