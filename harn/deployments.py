"""Read staging history and dispatch a single CI run for a verified commit."""

import asyncio
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from .config import Settings
from .git_transport import WorkspaceError, lookup_branch
from .git_urls import Host, Repository
from .interfaces import Failure, ProviderError, full_sha
from .provider_http import api_client, next_page, request


@dataclass(frozen=True)
class Release:
    id: str
    sha: str
    state: str
    date: datetime
    title: str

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
        self.repo = repo
        self.settings = settings
        self.transport = transport
        self.github = repo.host == Host.GITHUB
        self.root = ("/repos/" if self.github else "/2.0/repositories/") + repo.path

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
                return await self.bitbucket_history(client)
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
                result.append(Release(deployment, sha, state, date, item.get("description") or ""))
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
            if name != "staging":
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
            result.append(Release(item["uuid"], commit["hash"], status, timestamp(date),
                                  commit.get("message") or release.get("name") or ""))
        return sorted(result, key=lambda r: r.date, reverse=True)

    async def default_branch(self, client) -> str:
        try:
            repo = (await request(client, self.repo.host, "default branch", self.root)).json()
            branch = repo["default_branch"] if self.github else repo["mainbranch"]["name"]
            if isinstance(branch, str) and branch:
                return branch
        except ProviderError as exc:
            if self.github or exc.kind != Failure.DENIED:
                raise
            # A pipeline-only Bitbucket token may lack repository metadata access.
            try:
                return (await asyncio.to_thread(lookup_branch, self.repo, "")).name
            except WorkspaceError:
                raise exc from None
        raise ProviderError(self.repo.host, "default branch", Failure.MALFORMED)

    async def dispatch(self, sha: str) -> Run:
        if not full_sha(sha):
            raise ValueError("Expected a full commit SHA.")
        async with self.client("dispatch") as client:
            branch = await self.default_branch(client)
            if self.github:
                response = await request(client, self.repo.host, "dispatch",
                                         f"{self.root}/actions/workflows/deploy.yml/dispatches",
                                         payload={"ref": branch, "inputs": {"version": sha}}, expected_status=200)
                run = number(response.json()["workflow_run_id"])
                return Run(run, f"https://github.com/{self.repo.path}/actions/runs/{run}")
            target = {
                "type": "pipeline_ref_target", "ref_type": "branch", "ref_name": branch,
                "commit": {"type": "commit", "hash": sha},
                "selector": {"type": "custom", "pattern": "deploy"},
            }
            response = await request(client, self.repo.host, "dispatch", f"{self.root}/pipelines",
                                     payload={"target": target})
            data = response.json()
            build = number(data["build_number"])
            return Run(str(UUID(data["uuid"])), f"https://bitbucket.org/{self.repo.path}/pipelines/results/{build}")

    async def result(self, run_id: str) -> str | None:
        async with self.client("run status") as client:
            if self.github:
                path = f"{self.root}/actions/runs/{number(int(run_id))}"
            else:
                path = f"{self.root}/pipelines/{{{UUID(run_id)}}}"
            data = (await request(client, self.repo.host, "run status", path)).json()
            if self.github:
                if data["status"] != "completed":
                    return None
                return "success" if data["conclusion"] == "success" else "failure"
            state = data["state"]
            if state["name"] != "COMPLETED":
                return None
            return "success" if state["result"]["name"] == "SUCCESSFUL" else "failure"


def current(history: list[Release]) -> Release | None:
    return next((release for release in history if release.state == "success"), None)
