import asyncio
import logging

from sqlalchemy.exc import OperationalError

from . import start_modes, status
from .catalog import CatalogUnavailable, load_catalog, project_url
from .config import Settings
from .decline import work_guard
from .storage import ExecutionFailure, ProjectBase, Store
from .workspace import (
    WorkspaceError, checkout_path, ensure_scaffold, prepare_checkout, repository_identity,
    resolve_branch, task_directory, verify_checkout,
)


log = logging.getLogger(__name__)


def project_settings(catalog: dict[str, dict], alias: str, url: str, *, verify: bool = True) -> tuple[str, str, str]:
    entry = catalog.get(alias)
    if entry is None:
        raise WorkspaceError("Restore the registered alias in projects.toml.")
    current = project_url(entry)
    if not current or repository_identity(current) != repository_identity(url):
        raise WorkspaceError("Restore the registered repository URL in projects.toml.")
    if verify:
        for field in ("verification_image", "verification_command"):
            value = entry.get(field)
            if not isinstance(value, str) or not value.strip():
                raise WorkspaceError(f"Set {field} to a nonblank string in projects.toml.")
        if entry["verification_image"].strip().startswith("build://") and not entry.get("_verification_profile"):
            raise WorkspaceError("Restore the trusted verification profile in the catalog.")
    target = entry.get("target_branch", "")
    if not isinstance(target, str):
        raise WorkspaceError("Set target_branch to a branch name or omit it to use the default.")
    if not verify:
        return target.strip(), "", ""
    return target.strip(), entry["verification_image"].strip(), entry["verification_command"].strip()


async def prepare_one(settings: Settings, store: Store) -> bool:
    job = await store.claim_preparation()
    if job is None:
        return False
    with work_guard(settings.database_path, job.task_id) as acquired:
        if not acquired or not await preparing(store, job):
            return False
        await prepare_claimed(settings, store, job)
    return True


async def preparing(store, job):
    async with store.engine.connect() as conn:
        return bool((await conn.exec_driver_sql("""
            SELECT 1 FROM tasks WHERE id=? AND state='PREPARING' AND preparation_attempt=?
        """, (job.task_id, job.attempt))).first())


async def prepare_claimed(settings, store, job):
    project = None
    local_branch = f"ai/task-{job.task_id}"
    bases = await store.project_bases(job.task_id)
    try:
        retrying = job.attempt > 1
        drafting = job.mode == start_modes.DRAFT
        catalog = await asyncio.to_thread(load_catalog, settings) if retrying else None
        root = await asyncio.to_thread(task_directory, settings.workspace_root, job.task_id)
        for project, url in job.projects.items():
            if not await preparing(store, job):
                return
            path = await asyncio.to_thread(checkout_path, root, project)
            base = bases.get(project)
            if retrying or base is None or not await asyncio.to_thread(path.exists):
                if catalog is None:
                    catalog = await asyncio.to_thread(load_catalog, settings)
                target, image, command = project_settings(catalog, project, url, verify=drafting)
                if base is None:
                    branch, sha = await asyncio.to_thread(resolve_branch, url, target, settings)
                else:
                    branch, sha = base.branch, base.sha
                if not await preparing(store, job):
                    return
                base = await store.save_base(
                    job.task_id, project, ProjectBase(url, branch, sha, image, command),
                    profile=catalog[project].get("_verification_profile") if drafting else None,
                )
                bases[project] = base
            await asyncio.to_thread(prepare_checkout, root, project, base, local_branch, settings)

        project = None
        if not await preparing(store, job):
            return
        if drafting:
            await asyncio.to_thread(ensure_scaffold, root, job.task_id)
        for project in job.projects:
            path = await asyncio.to_thread(checkout_path, root, project)
            await asyncio.to_thread(verify_checkout, path, bases[project], local_branch)
    except (CatalogUnavailable, WorkspaceError, OSError) as exc:
        failure = ExecutionFailure("PREPARING", str(exc), project)
        await store.finish_preparation(job, failure)
        log.warning("Task #%s preparation failed: %s", job.task_id, failure)
    else:
        await store.finish_preparation(job, None)


async def run_preparations(settings: Settings, store: Store) -> None:
    while True:
        try:
            prepared = await prepare_one(settings, store)
            status.checkpoint()
            if not prepared:
                await asyncio.sleep(1)
        except OperationalError:
            status.retrying(3)
            log.warning("SQLite temporarily unavailable for workspace preparation")
            await asyncio.sleep(3)
