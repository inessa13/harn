"""Pin the read-only canonical OpenSpec input for each drafting turn."""

import asyncio
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .draft_runs import DraftError
from .recording import RecordingError, RecordingRepository


SAFE_PATH = re.compile(r"openspec/specs/(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)+spec\.md\Z")


@dataclass(frozen=True)
class Base:
    url: str
    branch: str
    sha: str
    files: dict[str, bytes]


async def read_specs(repo, head):
    for directory in ("openspec", "openspec/specs"):
        entry = await repo.git("ls-tree", "-z", head, "--", directory)
        if not entry:
            return {}
        if not entry.startswith(b"040000 tree "):
            raise RecordingError(f"Expected a directory at {directory} in the meta-repository.")
    entries = await repo.git("ls-tree", "-rz", head, "--", "openspec/specs")
    files = {}
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        info, _, raw_path = entry.partition(b"\t")
        if not info.startswith(b"100644 blob "):
            raise RecordingError("Expected only regular files in the canonical specification tree.")
        if not raw_path.endswith(b"/spec.md"):
            continue
        path = raw_path.decode()
        if not SAFE_PATH.fullmatch(path):
            raise RecordingError("Unsupported canonical specification path in the meta-repository.")
        data = await repo.git("cat-file", "blob", info.split()[-1].decode("ascii"))
        data.decode()
        files[path] = data
    return files


async def fetch(url, branch, settings):
    try:
        with TemporaryDirectory(prefix="harn-draft-meta-") as directory:
            repo = RecordingRepository(Path(directory), 0, url, {}, settings)
            await repo.initialize()
            branch = branch or await repo.default_branch()
            ref = f"refs/heads/{branch}"
            await repo.git("check-ref-format", ref, failure="Invalid meta-repository branch.")
            head = await repo.fetch(ref)
            return Base(url, branch, head, await read_specs(repo, head))
    except RecordingError as exc:
        raise DraftError(f"Could not load canonical specs from the meta-repository. {exc}") from exc
    except (OSError, ValueError) as exc:
        raise DraftError("Check Git access, the meta-repository URL and UTF-8 canonical files.") from exc


async def pinned(queue, run_id):
    async with queue.engine.connect() as conn:
        row = (await conn.exec_driver_sql("""
            SELECT meta_url,meta_branch,meta_sha,meta_files FROM draft_runs WHERE run_id=?
        """, (run_id,))).one()
    if row.meta_sha:
        if row.meta_files is None:
            raise DraftError("The saved canonical snapshot is no longer available.")
        return Base(row.meta_url, row.meta_branch, row.meta_sha,
                    {path: value.encode() for path, value in json.loads(row.meta_files).items()})
    base = await fetch(str(queue.settings.meta_repo_url), queue.settings.meta_repo_branch.strip(), queue.settings)
    # Commit before creating the worker. Keep the bytes until cleanup so recovery
    # does not depend on a branch still advertising the same commit.
    async with queue.engine.begin() as conn:
        saved = await conn.exec_driver_sql("""
            UPDATE draft_runs SET meta_url=?,meta_branch=?,meta_sha=?,meta_files=?
            WHERE run_id=? AND meta_sha IS NULL
        """, (base.url, base.branch, base.sha,
              json.dumps({path: value.decode() for path, value in base.files.items()}), run_id))
    return base if saved.rowcount else await pinned(queue, run_id)


def folder(root, run):
    return root / str(run.task_id) / f".canonical-{run.run_id}"


def remove(root, run):
    path = folder(root.resolve(), run)
    if path.resolve() != path:
        raise DraftError("Unexpected link in the canonical snapshot path.")
    if path.exists():
        shutil.rmtree(path)


def materialize(root, run, files):
    remove(root, run)
    target = folder(root.resolve(), run)
    target.mkdir(mode=0o700, parents=True)
    for name, data in files.items():
        if not SAFE_PATH.fullmatch(name):
            raise DraftError("Unsafe canonical path in the saved snapshot.")
        path = target / name.removeprefix("openspec/specs/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


async def prepare(queue, run):
    base = await pinned(queue, run.run_id)
    try:
        await asyncio.to_thread(materialize, queue.settings.workspace_root, run, base.files)
    except (OSError, RuntimeError) as exc:
        raise DraftError("Could not prepare the read-only canonical snapshot.") from exc
