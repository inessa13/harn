"""Git hosting operations bound to one registered repository."""

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum

import httpx

from .config import Settings
from .git_transport import Branch, lookup_branch
from .git_urls import Host, Repository
from .provider_http import Failure, ProviderError, api_client, next_page, request


class PullState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    MERGED = "merged"


@dataclass(frozen=True)
class PullRequest:
    repository: Repository
    source: str
    target: str
    number: int
    url: str
    state: PullState
    sha: str
    description: str


class GitProvider(ABC):
    commit_path: str
    pull_path: str
    number_key: str

    @property
    @abstractmethod
    def collection(self) -> str: ...

    @abstractmethod
    def _filters(self, source: str, target: str) -> dict: ...

    @abstractmethod
    def _page(self, response: httpx.Response) -> tuple[list, str | None]: ...

    @abstractmethod
    def _payload(self, source: str, target: str, title: str, description: str) -> dict: ...

    @abstractmethod
    def _branches(self, item: dict) -> tuple[str, str, str, str]: ...

    @abstractmethod
    def _details(self, item: dict) -> tuple[str, PullState, str, str]: ...

    def __init__(self, repository: Repository, settings: Settings | None = None,
                 *, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.transport = transport
        self.repository = repository

    def resolve_branch(self, target: str = "") -> Branch:
        return lookup_branch(self.repository, target.strip())

    def commit_url(self, sha: str) -> str:
        if not full_sha(sha):
            raise ValueError("Expected a full Git commit SHA.")
        repo = self.repository
        return f"https://{repo.host}/{repo.path}/{self.commit_path}/{sha}"

    async def find_pull_request(self, source: str, target: str) -> PullRequest | None:
        """Return absence only after checking every page, including terminal PRs."""
        host = self.repository.host
        match = None
        params = self._filters(source, target)
        async with api_client(host, "lookup", self.settings, self.transport) as client:
            try:
                while True:
                    response = await request(client, host, "lookup", self.collection, params=params)
                    items, link = self._page(response)
                    if not isinstance(items, list):
                        raise ValueError
                    for item in items:
                        candidate = await self._candidate(client, item, source, target)
                        if candidate is None:
                            continue
                        if match is not None:
                            raise ProviderError(host, "lookup", Failure.AMBIGUOUS)
                        match = candidate
                    if link is None:
                        return match
                    params["page"] = next_page(response, link)
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                raise ProviderError(host, "lookup", Failure.MALFORMED) from None

    async def create_pull_request(self, source: str, target: str, title: str, approval_url: str) -> PullRequest:
        """Issue exactly one POST. Reconcile conflicts and uncertain writes by lookup."""
        host = self.repository.host
        if not valid_approval(approval_url) or not all(x.strip() for x in (source, target, title)):
            raise ProviderError(host, "create", Failure.CONFLICT)
        description = f"Approved specification: {approval_url}"
        payload = self._payload(source, target, title, description)
        async with api_client(host, "create", self.settings, self.transport) as client:
            response = await request(client, host, "create", self.collection, payload=payload)
            try:
                pr = await self._candidate(client, response.json(), source, target)
                if not pr or pr.state != PullState.OPEN or pr.description.strip() != description:
                    raise ValueError
                return pr
            except (ProviderError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
                raise ProviderError(host, "create", Failure.UNCERTAIN, response.status_code) from None

    async def _candidate(self, client, item, source, target) -> PullRequest | None:
        number = item[self.number_key]
        if type(number) is not int or number <= 0:
            raise ValueError
        try:
            return self._parse(item, number, source, target)
        except KeyError:
            # A list or create response may contain only a summary.
            detail = await request(client, self.repository.host, "lookup", f"{self.collection}/{number}")
            item = detail.json()
            if type(item[self.number_key]) is not int or item[self.number_key] != number:
                raise ValueError
            return self._parse(item, number, source, target)

    def _parse(self, item, number, source, target) -> PullRequest | None:
        src_repo, src, dst_repo, dst = self._branches(item)
        if not all(isinstance(v, str) and v.strip() for v in (src_repo, src, dst_repo, dst)):
            raise ValueError
        repo = self.repository
        for path in (src_repo, dst_repo):
            if not re.fullmatch(r"[\w.-]+/[\w.-]+", path, re.ASCII) or {".", ".."} & set(path.split("/")):
                raise ValueError
        if (src, dst) != (source, target) or src_repo.lower() != repo.path or dst_repo.lower() != repo.path:
            return None
        url, state, sha, description = self._details(item)
        expected = f"https://{repo.host}/{repo.path}/{self.pull_path}/{number}"
        if not isinstance(url, str) or not url.isascii() or url.lower() != expected or not full_sha(sha):
            raise ValueError
        if not isinstance(description, str):
            raise ValueError
        return PullRequest(repo, source, target, number, url, state, sha, description)


def full_sha(value: str) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value))


def valid_approval(link: str) -> bool:
    base, _, sha = link.rpartition("/")
    url = base.rpartition("/")[0]
    if not url.startswith("https://") or not full_sha(sha):
        return False
    try:
        provider = provider_for(Repository.parse(url))
    except ValueError:
        return False
    return provider.commit_url(sha) == link.lower()


class GitHub(GitProvider):
    commit_path = "commit"
    pull_path = "pull"
    number_key = "number"

    @property
    def collection(self):
        return f"/repos/{self.repository.path}/pulls"

    def _filters(self, source, target):
        owner = self.repository.path.split("/")[0]
        return {"head": f"{owner}:{source}", "base": target, "state": "all", "per_page": 100}

    def _page(self, response):
        link = None
        for entry in response.headers.get_list("link", split_commas=True):
            part = re.fullmatch(r'<([^>]+)>;\s*rel="(next|prev|last|first)"', entry.strip())
            if not part:
                raise ValueError
            if part[2] == "next":
                if link is not None:
                    raise ValueError
                link = part[1]
        return response.json(), link

    def _payload(self, source, target, title, description):
        return {"title": title, "head": source, "base": target, "body": description}

    def _branches(self, item):
        head, base = item["head"], item["base"]
        return head["repo"]["full_name"], head["ref"], base["repo"]["full_name"], base["ref"]

    def _details(self, item):
        state = PullState(item["state"])
        if item.get("merged_at") or item.get("merged"):
            state = PullState.MERGED
        body = item["body"]
        return item["html_url"], state, item["head"]["sha"], "" if body is None else body


class Bitbucket(GitProvider):
    commit_path = "commits"
    pull_path = "pull-requests"
    number_key = "id"
    states = {"OPEN": PullState.OPEN, "MERGED": PullState.MERGED,
              "DECLINED": PullState.CLOSED, "SUPERSEDED": PullState.CLOSED}

    @property
    def collection(self):
        return f"/2.0/repositories/{self.repository.path}/pullrequests"

    def _filters(self, source, target):
        return {"state": list(self.states), "pagelen": 50}

    def _page(self, response):
        page = response.json()
        return page["values"], page.get("next")

    def _payload(self, source, target, title, description):
        return {"title": title, "source": {"branch": {"name": source}},
                "destination": {"branch": {"name": target}}, "description": description}

    def _branches(self, item):
        src, dst = item["source"], item["destination"]
        return (src["repository"]["full_name"], src["branch"]["name"],
                dst["repository"]["full_name"], dst["branch"]["name"])

    def _details(self, item):
        state = self.states.get(item["state"])
        if state is None:
            raise ValueError
        return (item["links"]["html"]["href"], state,
                item["source"]["commit"]["hash"], item["description"])


def provider_for(repository: Repository, settings: Settings | None = None,
                 *, transport: httpx.AsyncBaseTransport | None = None) -> GitProvider:
    adapter = {Host.GITHUB: GitHub, Host.BITBUCKET: Bitbucket}[repository.host]
    return adapter(repository, settings, transport=transport)
