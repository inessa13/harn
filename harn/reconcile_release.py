"""Operator recovery for a dispatch whose provider response was lost."""

import argparse
import asyncio
import json
from uuid import UUID

from . import release_runs, release_targets
from .config import Settings
from .deployments import Deployments, Run, number
from .git_urls import Host, Repository
from .interfaces import Blocked, ProviderError
from .storage import Store
from .task_releases import new_deployment


async def reconcile(settings, store, attempt, run_id, build=None):
    rows = await release_runs.active(store, settings.chat_id)
    row = next((r for r in rows if r.id == attempt), None)
    if not row or row.state != "UNKNOWN" or row.phase != "DEPLOYING" or row.run_id:
        raise Blocked("Expected an unresolved dispatch with no run ID.")
    data = json.loads(row.snapshot)
    repo = Repository.parse(data["repository"])
    if repo.host == Host.GITHUB:
        run_id = number(int(run_id))
        run = Run(run_id, f"https://github.com/{repo.path}/actions/runs/{run_id}")
    else:
        run = Run(str(UUID(run_id)), f"https://bitbucket.org/{repo.path}/pipelines/results/{number(build)}")
    async with store.engine.connect() as conn:
        used = await conn.exec_driver_sql("""
            SELECT 1 FROM release_attempts WHERE run_url=?
            UNION ALL SELECT 1 FROM release_attempts a, json_each(a.rollout) target
                WHERE json_extract(target.value, '$.run_url')=?
            UNION ALL SELECT 1 FROM rollbacks WHERE run_url=?
        """, (run.url, run.url, run.url))
        if used.first():
            raise Blocked("Run already belongs to a recorded operation.")
    # The operator supplies unique attribution. The adapter independently checks CI and the selected environment.
    ci = Deployments(repo, settings)
    rollout = release_targets.saved(row, data)
    name = release_targets.pending(rollout)
    if name:
        ci = ci.for_environment(name)
    baseline = rollout[name]["baseline"] if name else data["staging"]
    state, deployment = await ci.evidence(run, row.candidate)
    if state not in ("FAILED", "RELEASED") or not deployment or not new_deployment(repo, deployment, baseline):
        raise Blocked("No conclusive new deployment for this run and candidate.")
    if not await release_runs.advance(store, row, "DEPLOYING", run=run, deployment=deployment, settings=settings):
        raise Blocked("Attempt changed. Check /details.")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", type=int)
    parser.add_argument("run_id")
    parser.add_argument("--build", type=int, help="Bitbucket build number")
    args = parser.parse_args()
    settings = Settings()
    store = await Store.open(settings.database_path, legacy_model=settings.draft_model)
    try:
        await reconcile(settings, store, args.attempt, args.run_id, args.build)
    except (Blocked, ProviderError) as exc:
        parser.error(str(exc))
    except ValueError:
        parser.error("Invalid provider run identifier or build number.")
    finally:
        await store.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
