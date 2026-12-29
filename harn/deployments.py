"""Read one environment history and dispatch a single CI run for a verified commit."""

import asyncio
import re
from base64 import b64decode
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import yaml

from .config import Settings
from .git_transport import WorkspaceError, lookup_branch
from .git_urls import Host, Repository
from .interfaces import Blocked, Failure, ProviderError, full_sha
from .release_versioning import PROXY
from .provider_http import api_client, next_page, request


FIRST_PROXY = "Run the first manual Bitbucket custom deploy on master for staging and confirm its success."
# Protocol v1 accepts only the reviewed custom pipeline and forced-command client.
PROXY_FILES = {
    "bitbucket-pipelines.yml": "b7a1e6f4982c6b7e77b5afb2ba68812c72d6d7d94ce4ec3dd6ff15908bc4687c",
    "scripts/deploy.sh": "3f1f5999b5ac2fdd8d054e186898d2b7367594a8cfc334e5ae9ef8dea4bf86c9",
}


@dataclass(frozen=True)
class Release:
    id: str
    sha: str
    state: str
    date: datetime
    title: str
    run_url: str | None = None
    pipeline: str | None = None

    def __post_init__(self):
        if not self.id or not full_sha(self.sha) or not isinstance(self.title, str):
            raise ValueError


@dataclass(frozen=True)
class Run:
    id: str
    url: str


def timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def number(value: int) -> str:
    if type(value) is not int or value <= 0:
        raise ValueError
    return str(value)


class Deployments:
    def __init__(self, repo: Repository, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.environment = "staging"
        self.pipeline = "deploy"
        self.repo = repo
        self.settings = settings
        self.transport = transport
        self.github = repo.host == Host.GITHUB
        self.root = ("/repos/" if self.github else "/2.0/repositories/") + repo.path

    def for_environment(self, name):
        from .release_versioning import WS2, WS2_ENVIRONMENTS
        if name == self.environment:
            return self
        if name == "staging":
            return Deployments(self.repo, self.settings, self.transport)
        if self.repo != WS2 or name not in WS2_ENVIRONMENTS:
            raise Blocked("Invalid deployment environment.")
        scoped = Deployments(self.repo, self.settings, self.transport)
        scoped.environment = name
        scoped.pipeline = f"deploy-{name}"
        return scoped

    @asynccontextmanager
    async def client(self, operation):
        async with api_client(self.repo.host, operation, self.settings, self.transport) as client:
            if self.github:
                client.headers["X-GitHub-Api-Version"] = "2026-03-10"
            try:
                yield client
            except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, OverflowError):
                kind = Failure.UNCERTAIN if operation == "dispatch" else Failure.MALFORMED
                raise ProviderError(self.repo.host, operation, kind) from None

    async def pages(self, client, resource):
        path = f"{self.root}/{resource}"
        params = {"environment": "staging", "per_page": 100} if self.github else {"pagelen": 100}
        while True:
            response = await request(client, self.repo.host, "deployments", path, params=params)
            data = response.json()
            if self.github:
                items = data
                link = response.links.get("next", {}).get("url")
                # GitHub can return canonical numeric repository URLs in Link.
                if link and re.fullmatch(r"/repositories/\d+/deployments", urlsplit(link).path):
                    link = urlsplit(link)._replace(path=path).geturl()
            else:
                items, link = data["values"], data.get("next")
            if not isinstance(items, list):
                raise ValueError
            for item in items:
                yield item
            if not link:
                return
            params["page"] = next_page(response, link)

    async def history(self, limit: int | None = None, prefix: str = "") -> list[Release]:
        """Newest first. Always include the current success even beyond the displayed page."""
        async with self.client("deployments") as client:
            if not self.github:
                history = await self.bitbucket_history(client)
                if self.repo == PROXY:
                    return await self.proxy_history(client, history, limit, prefix)
                return history
            result = []
            active_sha = None
            async for item in self.pages(client, "deployments"):
                if item["environment"] != "staging":
                    continue
                sha = item["sha"]
                if active_sha and prefix and not sha.startswith(prefix):
                    continue
                deployment = number(item["id"])
                statuses = (await request(client, self.repo.host, "statuses",
                            f"{self.root}/deployments/{deployment}/statuses")).json()
                if not isinstance(statuses, list):
                    raise ValueError
                # A later successful deployment can mark earlier successes inactive.
                status = next((s for s in statuses if s["state"] != "inactive"), {})
                state = status.get("state", "pending")
                date = timestamp(status.get("created_at") or item["created_at"])
                result.append(Release(deployment, sha, state, date, item.get("description") or "", status.get("log_url")))
                if state == "success":
                    active_sha = active_sha or sha
                    if not prefix and limit is None and sha != active_sha:
                        break  # Previous distinct successful revision.
                    if sha == prefix:
                        break  # A full SHA already matched.
                if active_sha and limit and len(result) >= limit:
                    break
            return result

    async def bitbucket_history(self, client):
        result = []
        environments = None
        async for item in self.pages(client, "deployments"):
            environment = item["environment"]
            name = environment.get("name")
            if not name:
                if environments is None:
                    environments = {e["uuid"]: e["name"] async for e in self.pages(client, "environments")}
                name = environments.get(environment["uuid"])
            if name != self.environment:
                continue
            state = item["state"]
            if state["name"] == "UNDEPLOYED":
                continue
            release = item["release"]
            commit = release["commit"]
            status = "in_progress"
            if state["name"] == "COMPLETED":
                status = "success" if state["status"]["name"] == "SUCCESSFUL" else "failure"
            date = (state.get("completion_date") or state.get("start_date") or state.get("completed_on")
                    or state.get("started_on") or item.get("created_on") or release["created_on"])
            pipeline = release.get("pipeline") or item.get("pipeline") or {}
            result.append(Release(item["uuid"], commit["hash"], status, timestamp(date),
                                  commit.get("message") or release.get("name") or "", pipeline=pipeline.get("uuid")))
        return sorted(result, key=lambda r: r.date, reverse=True)

    async def proxy_files(self, client, sha):
        if not re.fullmatch("[0-9a-f]{40}", sha):
            raise Blocked("Expected a full reverse-proxy commit.")
        for name, expected in PROXY_FILES.items():
            response = await request(client, self.repo.host, "proxy deployment protocol",
                                     f"{self.root}/src/{sha}/{name}")
            if sha256(response.content).hexdigest() != expected:
                raise Blocked(f"Incompatible reverse-proxy deployment protocol at {sha}. Review {name}.")

    async def proxy_run(self, client, release):
        uid = str(UUID(release.pipeline))
        data = (await request(client, self.repo.host, "proxy deployment run",
                              f"{self.root}/pipelines/{{{uid}}}")).json()
        build = number(data["build_number"])
        return Run(uid, f"https://bitbucket.org/{self.repo.path}/pipelines/results/{build}")

    async def proxy_history(self, client, history, limit, prefix):
        """A successful legacy script or tag alone cannot authorize a rollback."""
        from .git_providers import Bitbucket

        active = current(history)
        if not active:
            return history
        api = Bitbucket(self.repo, self.settings, transport=self.transport)
        master = (await request(client, self.repo.host, "master",
                                f"{self.root}/refs/branches/master")).json()["target"]["hash"]
        for i, entry in enumerate(history):
            if entry.state != "success" or (entry != active and
                    ((limit and i >= limit) or not entry.sha.startswith(prefix))):
                continue
            try:
                if not entry.pipeline or sum(r.pipeline == entry.pipeline for r in history) != 1:
                    raise Blocked("Missing or ambiguous staging pipeline UUID.")
                await self.proxy_files(client, entry.sha)
                run = await self.proxy_run(client, entry)
                if (await self.result(run.id, expected=run, sha=entry.sha) != "success"
                        or not await api.ancestor(entry.sha, master)):
                    raise Blocked("Unproven staging run or revision outside master.")
            except (Blocked, ProviderError) as exc:
                if isinstance(exc, ProviderError) and exc.status != 404 and exc.operation != "run identity":
                    raise
                if entry == active:
                    raise Blocked(f"Cannot verify current staging deployment. {exc} {FIRST_PROXY}") from None
                history[i] = replace(entry, state="incompatible")
        return history

    async def recover_proxy(self, sha, baseline):
        """Only one new, independently verified deployment may resolve a lost POST."""
        async with self.client("proxy deployment recovery") as client:
            history = await self.bitbucket_history(client)
            if (len(history) < 2 or history[1].id != baseline["latest"]
                    or history[0].sha != sha or not history[0].pipeline
                    or history[0].id in (baseline["latest"], baseline["current"])
                    or history[0].date <= history[1].date):
                return None
            run = await self.proxy_run(client, history[0])
        state, deployment = await self.evidence(run, sha)
        if state in ("RELEASED", "FAILED") and deployment == history[0].id:
            return run
        return None

    async def default_branch(self, client) -> str:
        try:
            repo = (await request(client, self.repo.host, "default branch", self.root)).json()
            branch = repo["default_branch"] if self.github else repo["mainbranch"]["name"]
            if isinstance(branch, str) and branch:
                return branch
        except ProviderError as exc:
            if self.github or exc.kind != Failure.DENIED or exc.status == 401:
                raise
            # A pipeline-only Bitbucket token may lack repository metadata access.
            try:
                return (await asyncio.to_thread(lookup_branch, self.repo, "", self.settings)).name
            except WorkspaceError:
                raise exc from None
        raise ProviderError(self.repo.host, "default branch", Failure.MALFORMED)

    async def _workflow_digest(self, client: httpx.AsyncClient, ref: str) -> str:
        try:
            response = await request(client, self.repo.host, "Deploy workflow",
                                     f"{self.root}/contents/.github/workflows/deploy.yml", params={"ref": ref})
            source = b64decode(response.json()["content"])
            config = yaml.safe_load(source)
            # PyYAML interprets the unquoted Actions key 'on' as boolean True.
            triggers = config.get("on", config.get(True))
            version = triggers["workflow_dispatch"]["inputs"]["version"]
            if (version.get("type", "string") != "string" or "push" in triggers
                    or not isinstance(config["jobs"], dict) or not config["jobs"]):
                raise ValueError
        except ProviderError as exc:
            if exc.status == 404:
                raise Blocked(f"Deploy workflow missing or inaccessible at {ref}. Check deploy.yml.") from None
            raise
        except (yaml.YAMLError, KeyError, AttributeError, TypeError, ValueError, RecursionError):
            raise Blocked(f"Incompatible Deploy workflow at {ref}. Check deploy.yml jobs and manual version input.") from None
        return sha256(source).hexdigest()

    async def verified_workflow(self, head: str, merge: str | None = None) -> str:
        """Read immutable GitHub revisions, including after a restart or branch deletion."""
        if not self.github or not full_sha(head) or (merge is not None and not full_sha(merge)):
            raise ValueError
        async with self.client("Deploy workflow") as client:
            expected = await self._workflow_digest(client, head)
            if merge is not None and await self._workflow_digest(client, merge) != expected:
                raise Blocked("Deploy workflow on the merge commit differs from the verified PR. Review deploy.yml.")
            return expected

    async def preflight(self, revision: str):
        """Snapshot the dispatch contract, live activity and staging boundary."""
        if not full_sha(revision):
            raise ValueError
        history = await self.history(limit=1)
        active = current(history)
        if not active and self.repo == PROXY:
            raise Blocked(FIRST_PROXY)
        if not active:
            raise Blocked(f"No successful {self.environment} deployment. Configure reporting and deploy manually first.")
        latest = history[0]
        if latest.state not in ("success", "failure", "error"):
            raise Blocked(f"Another {self.environment} deployment is pending.")
        async with self.client("deployment configuration") as client:
            async def read(resource, **params):
                return await request(client, self.repo.host, "deployment configuration",
                                     f"{self.root}/{resource}", params=params)

            branch = await self.default_branch(client)
            try:
                if self.github:
                    workflow = "actions/workflows/deploy.yml"
                    meta = (await read(workflow)).json()
                    if meta["state"] != "active" or meta["path"] != ".github/workflows/deploy.yml":
                        raise Blocked("Enable the Deploy workflow.")
                    if self.repo.path.endswith("/harn") and branch != "master":
                        raise Blocked("harn requires master as the workflow ref.")
                    digest = await self._workflow_digest(client, branch)
                    run_link = f"https://github.com/{self.repo.path}/actions/runs/"
                    if not re.fullmatch(re.escape(run_link) + r"[1-9][0-9]*", active.run_url or "", re.IGNORECASE):
                        raise Blocked("Deploy needs staging reporting with run links.")
                    runs = (await read(workflow + "/runs", per_page=100)).json()["workflow_runs"]
                    if any(r["status"] != "completed" for r in runs):
                        raise Blocked("Another Deploy run is pending.")
                else:
                    if self.repo == PROXY:
                        if branch != "master":
                            raise Blocked("reverse-proxy requires master.")
                        await self.proxy_files(client, revision)
                    source = (await read(f"src/{revision}/bitbucket-pipelines.yml")).content
                    digest = sha256(source).hexdigest()
                    steps = yaml.safe_load(source)["pipelines"]["custom"][self.pipeline]
                    targets = [s.get("step", {}).get("deployment") for s in steps]
                    if self.environment not in targets or (self.environment != "staging" and (
                            branch != "master" or targets != [self.environment])):
                        raise Blocked(f"Check the {self.environment} step in the custom {self.pipeline} pipeline.")
                    if not active.pipeline:
                        raise Blocked(f"{self.environment.capitalize()} reporting needs a pipeline identifier.")
                    UUID(active.pipeline)
                    runs = (await read("pipelines", sort="-created_on", pagelen=100)).json()["values"]
                    if any(r["state"]["name"] != "COMPLETED"
                           and r["target"].get("selector", {}).get("pattern") == self.pipeline for r in runs):
                        raise Blocked("Another deploy pipeline is pending.")
            except ProviderError as exc:
                if exc.status == 404:
                    raise Blocked("Deploy configuration is missing or inaccessible.") from None
                raise
            except (yaml.YAMLError, KeyError, AttributeError, TypeError, ValueError, RecursionError):
                raise Blocked(f"Incompatible deployment configuration. Check the {self.environment} contract.") from None
            return {
                "branch": branch, "config": digest, "current": active.id, "sha": active.sha,
                "latest": latest.id, "state": latest.state, "latest_sha": latest.sha,
            }

    async def evidence(self, run: Run, sha: str):
        """A terminal CI status alone cannot prove a staging deployment."""
        result = await self.result(run.id, expected=run, sha=sha)
        if not result:
            return None, None
        async with self.client("deployment evidence") as client:
            if self.github:
                matches = []
                async for item in self.pages(client, "deployments"):
                    if item["environment"] != "staging":
                        continue
                    deployment = number(item["id"])
                    statuses = (await request(client, self.repo.host, "statuses",
                                f"{self.root}/deployments/{deployment}/statuses")).json()
                    status = next((s for s in statuses if s["state"] != "inactive"), {})
                    if status.get("log_url") == run.url:
                        matches.append((deployment, item["sha"], status["state"]))
                        break
            else:
                matches = [(r.id, r.sha, r.state) for r in await self.bitbucket_history(client)
                           if r.pipeline and UUID(r.pipeline) == UUID(run.id)]
            if not matches:
                return ("FAILED" if result == "failure" else None), None
            deployment, actual, state = matches[0]
            if len(matches) != 1 or actual != sha:
                return "UNKNOWN", deployment
            if state in ("success", "failure", "error"):
                if (result == "success") != (state == "success"):
                    return "UNKNOWN", deployment
                return ("RELEASED" if state == "success" else "FAILED"), deployment
            return None, deployment

    async def dispatch(self, sha: str, *, branch=None) -> Run:
        if not full_sha(sha):
            raise ValueError("Expected a full commit SHA.")
        async with self.client("dispatch") as client:
            branch = branch or await self.default_branch(client)
            if self.github:
                response = await request(client, self.repo.host, "dispatch",
                                         f"{self.root}/actions/workflows/deploy.yml/dispatches",
                                         payload={"ref": branch, "inputs": {"version": sha}}, expected_status=200)
                run = number(response.json()["workflow_run_id"])
                return Run(run, f"https://github.com/{self.repo.path}/actions/runs/{run}")
            if (self.environment != "staging" or self.repo == PROXY) and branch != "master":
                raise Blocked("Deployment requires master.")
            target = {
                "type": "pipeline_ref_target", "ref_type": "branch", "ref_name": branch,
                "commit": {"type": "commit", "hash": sha},
                "selector": {"type": "custom", "pattern": self.pipeline},
            }
            response = await request(client, self.repo.host, "dispatch", f"{self.root}/pipelines",
                                     payload={"target": target})
            data = response.json()
            build = number(data["build_number"])
            return Run(str(UUID(data["uuid"])), f"https://bitbucket.org/{self.repo.path}/pipelines/results/{build}")

    async def result(self, run_id: str, *, expected=None, sha=None) -> str | None:
        async with self.client("run status") as client:
            if self.github:
                path = f"{self.root}/actions/runs/{number(int(run_id))}"
            else:
                path = f"{self.root}/pipelines/{{{UUID(run_id)}}}"
            data = (await request(client, self.repo.host, "run status", path)).json()
            if expected:
                if self.github:
                    valid = (number(data["id"]) == run_id and data["html_url"] == expected.url
                             and data["repository"]["full_name"].lower() == self.repo.path
                             and data["event"] == "workflow_dispatch" and data["path"] == ".github/workflows/deploy.yml")
                else:
                    target = data["target"]
                    valid = (str(UUID(data["uuid"])) == run_id and target["commit"]["hash"] == sha
                             and data["repository"]["full_name"].lower() == self.repo.path
                             and target["selector"]["pattern"] == self.pipeline
                             and ((self.environment == "staging" and self.repo != PROXY) or (
                                 target["selector"]["type"] == "custom"
                                 and target["type"] == "pipeline_ref_target"
                                 and target["ref_name"] == "master" and target["ref_type"] == "branch"))
                             and expected.url.endswith("/" + number(data["build_number"])))
                if not valid:
                    raise ProviderError(self.repo.host, "run identity", Failure.MALFORMED)
            if self.github:
                if data["status"] != "completed":
                    return None
                if expected and data["conclusion"] not in ("success", "failure", "cancelled", "timed_out", "skipped",
                                                           "action_required", "startup_failure"):
                    raise ProviderError(self.repo.host, "run conclusion", Failure.MALFORMED)
                return "success" if data["conclusion"] == "success" else "failure"
            state = data["state"]
            if state["name"] != "COMPLETED":
                return None
            if expected and state["result"]["name"] not in ("SUCCESSFUL", "FAILED", "STOPPED", "ERROR", "EXPIRED"):
                raise ProviderError(self.repo.host, "pipeline result", Failure.MALFORMED)
            return "success" if state["result"]["name"] == "SUCCESSFUL" else "failure"


def current(history: list[Release]) -> Release | None:
    return next((release for release in history if release.state == "success"), None)
