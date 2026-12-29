"""Git hosting operations bound to one registered repository."""

import asyncio
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from .config import Settings
from .git_transport import Branch, lookup_branch
from .git_urls import Host, Repository
from .interfaces import Failure, GitProvider, Inspection, ProviderError, PullRequest, PullState, full_sha
from .provider_http import api_client, next_page, request
from .versions import stable_version

TAG_OPERATION = "version tags"
TAG_PAGES = 10


@dataclass(frozen=True)
class TagRelease:
    tag: str
    sha: str
    date: datetime


def merge_token(settings):
    path = settings.github_git_token_path if settings else None
    try:
        token = path.read_bytes().removesuffix(b"\n").removesuffix(b"\r") if path else b""
    except OSError:
        token = b""
    if not re.fullmatch(rb"[A-Za-z0-9_]+", token):
        raise ProviderError(Host.GITHUB, "merge token file", Failure.CREDENTIALS)
    return token.decode("ascii")


class HostedRepository(ABC):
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
        return lookup_branch(self.repository, target.strip(), self.settings)

    def commit_url(self, sha: str) -> str:
        if not full_sha(sha):
            raise ValueError("Expected a full Git commit SHA.")
        repo = self.repository
        return f"https://{repo.host}/{repo.path}/{self.commit_path}/{sha}"

    @property
    def root(self):
        return self.collection.rsplit("/", 1)[0]

    async def _stable_tags(self, client, *, page_limit=None):
        host = self.repository.host
        github = host == Host.GITHUB
        path = f"{self.root}/{'tags' if github else 'refs/tags'}"
        params = {"per_page" if github else "pagelen": 100}
        while True:
            response = await request(client, host, TAG_OPERATION, path, params=params)
            data = response.json()
            entries = data if github else data["values"]
            if not isinstance(entries, list):
                raise ValueError
            for entry in entries:
                tag = entry["name"]
                if not isinstance(tag, str):
                    raise ValueError
                version = stable_version(tag[1:]) if tag.startswith("v") else None
                if version is None:
                    continue
                target = entry["commit"]["sha"] if github else await self.revision(entry["target"]["hash"])
                if not full_sha(target):
                    raise ValueError
                if github or entry["target"]["type"] == "commit":
                    yield version, tag, target
            link = response.links.get("next", {}).get("url") if github else data.get("next")
            if link is None:
                return
            if github and re.fullmatch(r"/repositories/[0-9]+/tags", urlsplit(link).path):
                link = urlsplit(link)._replace(path=path).geturl()
            params["page"] = next_page(response, link)
            if page_limit and params["page"] > page_limit:
                raise ProviderError(host, TAG_OPERATION, Failure.TRANSPORT)

    async def version_tags(self, shas):
        """Return the highest exact version tag for each matched SHA, or raise on incomplete evidence."""
        host = self.repository.host
        found = {}
        async with api_client(host, TAG_OPERATION, self.settings, self.transport) as client:
            try:
                async for version, tag, target in self._stable_tags(client, page_limit=TAG_PAGES):
                    if target not in shas or (target in found and found[target][0] >= version):
                        continue
                    if host == Host.GITHUB:
                        resolved = await self._github_tag_commit(client, tag)
                        if resolved is None:
                            continue
                        if resolved != target:
                            raise ValueError
                    found[target] = (version, tag)
                return {sha: tag for sha, (_, tag) in found.items()}
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                raise ProviderError(host, TAG_OPERATION, Failure.MALFORMED) from None

    async def _github_tag_commit(self, client, tag):
        host = self.repository.host
        path = f"{self.root}/git/ref/tags/{tag}"
        data = (await request(client, host, TAG_OPERATION, path)).json()
        if data["ref"] != f"refs/tags/{tag}":
            raise ValueError
        target = data["object"]
        for _ in range(8):
            sha, kind = target["sha"], target["type"]
            if not full_sha(sha):
                raise ValueError
            if kind == "commit":
                return sha
            if kind in ("blob", "tree"):
                return None
            if kind != "tag":
                raise ValueError
            data = (await request(client, host, TAG_OPERATION, f"{self.root}/git/tags/{sha}")).json()
            if data["sha"] != sha:
                raise ValueError
            target = data["object"]
        raise ValueError

    async def _read(self, path, *, params=None):
        host = self.repository.host
        async with api_client(host, "release inspection", self.settings, self.transport) as client:
            response = await request(client, host, "release inspection", f"{self.root}/{path}", params=params)
            try:
                data = response.json()
                if isinstance(data, dict):
                    return data
            except (ValueError, RecursionError):
                pass
            raise ProviderError(host, "release inspection", Failure.MALFORMED)

    async def revision(self, value, operation="commit revision"):
        if full_sha(value):
            return value
        if (self.repository.host == Host.BITBUCKET and isinstance(value, str)
                and re.fullmatch("[0-9a-f]{12,39}", value)):
            commit = await self._read(f"commit/{value}")
            sha = commit.get("hash")
            if full_sha(sha) and len(sha) == 40 and sha.startswith(value):
                return sha
        raise ProviderError(self.repository.host, operation, Failure.MALFORMED)

    async def inspect_pull(self, number):
        host = self.repository.host
        if type(number) is not int or number <= 0:
            raise ProviderError(host, "PR number", Failure.MALFORMED)
        github = host == Host.GITHUB
        item = await self._read(f"{'pulls' if github else 'pullrequests'}/{number}")
        try:
            _, source, _, target = self._branches(item)
            pr = await self._parse(item, number, source, target)
            if not pr or type(item[self.number_key]) is not int or item[self.number_key] != number:
                raise ValueError
            merge = None
            if pr.state == PullState.MERGED:
                merge = item["merge_commit_sha"] if github else item["merge_commit"]["hash"]
                merge = await self.revision(merge)
            if github:
                ready = item.get("mergeable") is True and item.get("mergeable_state") == "clean"
                base = item["base"].get("sha")
            else:
                ready = not item.get("conflicted") and item.get("mergeable", True) is True
                base = (item["destination"].get("commit") or {}).get("hash")
            if not github and base:
                base = await self.revision(base, "missing or invalid PR destination revision")
            if not full_sha(base):
                raise ProviderError(host, "missing or invalid PR destination revision", Failure.MALFORMED)
            master = await self._read("branches/master" if github else "refs/branches/master")
            tip = master["commit"]["sha"] if github else await self.revision(master["target"]["hash"])
            if master["name"] != "master" or not full_sha(tip):
                raise ValueError
            draft = bool(item.get("draft"))
            return Inspection(pr, tip, merge, ready and not draft and base == tip, base, draft,
                              merge_state=item.get("mergeable_state") if github else None)
        except (ValueError, TypeError, AttributeError, KeyError):
            raise ProviderError(host, "PR identity or merge evidence", Failure.MALFORMED) from None

    async def parents(self, sha):
        github = self.repository.host == Host.GITHUB
        if full_sha(sha):
            data = await self._read(f"{'commits' if github else 'commit'}/{sha}")
            key = "sha" if github else "hash"
            try:
                parents = [await self.revision(p[key]) for p in data["parents"]]
                if data[key] == sha and all(map(full_sha, parents)):
                    return parents
            except (TypeError, KeyError):
                pass
        raise ProviderError(self.repository.host, "merge parents", Failure.MALFORMED)

    async def ancestor(self, base, tip):
        current, _ = await self.compare(base, tip)
        return current

    async def compare(self, base, tip, *, counts=False):
        """Prove ancestry and optionally report how far tip is behind/ahead of base."""
        host = self.repository.host
        if not full_sha(base) or not full_sha(tip):
            raise ProviderError(host, "commit ancestry", Failure.MALFORMED)
        if base == tip:
            return True, (0, 0) if counts else None
        if host == Host.GITHUB:
            result = await self._read(f"compare/{base}...{tip}")
            common = result.get("merge_base_commit")
            sha = common.get("sha") if isinstance(common, dict) else None
        else:
            sha = await self.revision((await self._read(f"merge-base/{base}..{tip}")).get("hash"), "commit ancestry")
        if not full_sha(sha):
            raise ProviderError(host, "commit ancestry", Failure.MALFORMED)
        current = sha == base
        if not counts:
            return current, None
        if host == Host.GITHUB:
            behind, ahead = result.get("behind_by"), result.get("ahead_by")
            if any(type(n) is not int or n < 0 for n in (behind, ahead)):
                return current, None
        else:
            try:
                async with asyncio.timeout(10), api_client(host, "commit counts", self.settings, self.transport) as client:
                    behind = await self._commit_count(client, base, tip)
                    ahead = await self._commit_count(client, tip, base)
            except (ProviderError, TimeoutError, ValueError, TypeError, KeyError, RecursionError, httpx.InvalidURL):
                return current, None
        if (behind == 0) != current or (ahead == 0) != (sha == tip):
            return current, None
        return current, (behind, ahead)

    async def _commit_count(self, client, include, exclude):
        path = f"{self.root}/commits"
        filters = dict(include=include, exclude=exclude, pagelen="100")
        params = httpx.QueryParams(filters)
        pages, commits = set(), set()
        while params not in pages:
            pages.add(params)
            response = await request(client, Host.BITBUCKET, "commit counts", path, params=params)
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data["values"], list):
                raise ValueError
            for item in data["values"]:
                sha = item["hash"]
                if not full_sha(sha) or sha in commits:
                    raise ValueError
                commits.add(sha)
            if data.get("next") is None:
                return len(commits)
            # Bitbucket commits use opaque cursors. Keep the origin, path and revision filters fixed.
            link = httpx.URL(data["next"])
            if (link.scheme != "https" or link.netloc != response.request.url.netloc
                    or link.path != path or link.userinfo or link.fragment):
                raise ValueError
            if any(k in link.params and link.params.get_list(k) != [v] for k, v in filters.items()):
                raise ValueError
            params = link.params.merge(filters)
        raise ValueError

    async def merge(self, expected):
        host = self.repository.host
        pr = expected.pr
        if (pr.repository != self.repository or pr.target != "master" or pr.state != PullState.OPEN
                or not expected.current_base or not expected.ready or await self.inspect_pull(pr.number) != expected):
            raise ProviderError(host, "PR changed or blocked", Failure.CONFLICT)
        path = f"{self.collection}/{pr.number}/merge"
        if host == Host.GITHUB:
            # This client lives for exactly one fixed-origin PUT. No token fallback.
            token = merge_token(self.settings)
            async with httpx.AsyncClient(base_url="https://api.github.com", trust_env=False,
                                         follow_redirects=False, transport=self.transport,
                                         headers={"Authorization": f"Bearer {token}"}) as client:
                result = await request(client, host, "merge", path, put=True, expected_status=200,
                                       payload={"merge_method": "merge", "sha": pr.sha})
            try:
                data = result.json()
                if data["merged"] is True and full_sha(data["sha"]):
                    return data["sha"]
            except (ValueError, KeyError, TypeError, RecursionError):
                pass
            raise ProviderError(host, "merge", Failure.UNCERTAIN)
        async with api_client(host, "merge", self.settings, self.transport) as client:
            result = await request(client, host, "merge", path, expected_status=(200, 202),
                                   payload={"merge_strategy": "merge_commit"})
            if result.status_code == 202:
                return None  # Poll the recorded PR, never follow arbitrary response URLs.
            try:
                return await self.revision(result.json()["merge_commit"]["hash"])
            except (ProviderError, ValueError, KeyError, TypeError, RecursionError):
                pass
            raise ProviderError(host, "merge", Failure.UNCERTAIN)

    async def find_pull_request(self, source: str, target: str, *, open_only: bool = False) -> PullRequest | None:
        """Check every page. Initial publication also considers terminal PRs."""
        host = self.repository.host
        match = None
        params = self._filters(source, target)
        if open_only:
            params["state"] = "open" if host == Host.GITHUB else "OPEN"
        async with api_client(host, "lookup", self.settings, self.transport) as client:
            try:
                while True:
                    response = await request(client, host, "lookup", self.collection, params=params)
                    items, link = self._page(response)
                    if not isinstance(items, list):
                        raise ValueError
                    for item in items:
                        candidate = await self._candidate(client, item, source, target)
                        if candidate is None or (open_only and candidate.state != PullState.OPEN):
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
            return await self._parse(item, number, source, target)
        except KeyError:
            # A list or create response may contain only a summary.
            detail = await request(client, self.repository.host, "lookup", f"{self.collection}/{number}")
            item = detail.json()
            if type(item[self.number_key]) is not int or item[self.number_key] != number:
                raise ValueError
            return await self._parse(item, number, source, target)

    async def _parse(self, item, number, source, target) -> PullRequest | None:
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
        sha = await self.revision(sha)
        expected = f"https://{repo.host}/{repo.path}/{self.pull_path}/{number}"
        if not isinstance(url, str) or not url.isascii() or url.lower() != expected:
            raise ValueError
        if not isinstance(description, str):
            raise ValueError
        return PullRequest(repo, source, target, number, url, state, sha, description)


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


class GitHub(HostedRepository):
    commit_path = "commit"
    pull_path = "pull"
    number_key = "number"

    async def tag_history(self, offset=0, limit=5):
        """Sort the entire collection, then verify and date only the visible page."""
        host = self.repository.host
        async with api_client(host, TAG_OPERATION, self.settings, self.transport) as client:
            try:
                tags = {}
                async for version, tag, target in self._stable_tags(client):
                    if tags.setdefault(version, (tag, target)) != (tag, target):
                        raise ValueError
                versions = sorted(tags, reverse=True)
                page = []
                for version in versions[offset:offset + limit]:
                    tag, sha = tags[version]
                    if await self._github_tag_commit(client, tag) != sha:
                        raise ValueError
                    commit = (await request(client, host, TAG_OPERATION, f"{self.root}/commits/{sha}")).json()
                    date = datetime.fromisoformat(commit["commit"]["committer"]["date"])
                    if commit["sha"] != sha or not date.tzinfo:
                        raise ValueError
                    page.append(TagRelease(tag, sha, date.astimezone(UTC)))
                return page, len(versions)
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
                raise ProviderError(host, TAG_OPERATION, Failure.MALFORMED) from None

    async def release_version_passed(self, live):
        """Bind the latest workflow attempt and its successful job to both checked tips."""
        pr = live.pr
        if not live.current_base or pr.repository != self.repository:
            return False
        runs = await self._read("actions/workflows/release-version.yml/runs",
                                params={"event": "pull_request", "head_sha": pr.sha, "per_page": 1})
        try:
            run, = runs["workflow_runs"]
            number, attempt = run["id"], run["run_attempt"]
            if (type(number) is not int or number <= 0 or type(attempt) is not int or attempt <= 0
                    or run["event"] != "pull_request" or run["path"] != ".github/workflows/release-version.yml"
                    or run["head_sha"] != pr.sha or run["status"] != "completed" or run["conclusion"] != "success"
                    or run["display_title"] != f"Release version {pr.sha} on {live.master}"
                    or not any(p["number"] == pr.number and p["head"]["sha"] == pr.sha
                               and p["base"]["ref"] == "master" and p["base"]["sha"] == live.master
                               for p in run["pull_requests"])):
                return False
            result = await self._read(f"actions/runs/{number}/attempts/{attempt}/jobs")
            job, = (job for job in result["jobs"] if job["name"] == "Check release version")
            return (job["run_id"] == number and job["run_attempt"] == attempt and job["head_sha"] == pr.sha
                    and job["status"] == "completed" and job["conclusion"] == "success")
        except (ValueError, TypeError, KeyError):
            return False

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


class Bitbucket(HostedRepository):
    commit_path = "commits"
    pull_path = "pull-requests"
    number_key = "id"
    states = {"OPEN": PullState.OPEN, "MERGED": PullState.MERGED,
              "DECLINED": PullState.CLOSED, "SUPERSEDED": PullState.CLOSED}

    async def release_version_passed(self, live):
        """Only the newest PR run may authorize a merge. Ignore branch and deploy runs."""
        pr = live.pr
        if not live.current_base or pr.repository != self.repository or pr.target != "master":
            return False

        def successful(item):
            state = item["state"]
            return state["name"] == "COMPLETED" and state["result"]["name"] == "SUCCESSFUL"

        try:
            page = await self._read("pipelines", params={
                "sort": "-created_on", "pagelen": 100, "target.commit.hash": pr.sha,
            })
            run = next((item for item in page["values"]
                        if item["target"].get("pullrequest", {}).get("id") == pr.number), None)
            if not run or not successful(run):
                return False
            target = run["target"]
            uid = run["uuid"]
            if (not re.fullmatch(r"\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}", uid)
                    or run["repository"]["full_name"].lower() != self.repository.path
                    or target["type"] != "pipeline_pullrequest_target"
                    or target["selector"]["type"] != "pull-requests"
                    or type(target["pullrequest"]["id"]) is not int
                    or target["source"] != pr.source or target["destination"] != "master"
                    or await self.revision(target["commit"]["hash"]) != pr.sha
                    or await self.revision(target["destination_commit"]["hash"]) != live.master):
                return False
            steps = await self._read(f"pipelines/{uid}/steps", params={"pagelen": 100})
            required = {"Check release version"}
            if self.repository.path == "davo/reverse-proxy":
                required.add("Validate Caddy and run shell tests")
            elif self.repository.path == "davo/ws2":
                required.add("PostgreSQL and Redis integration tests")
            else:
                required.update(("Django tests", "Build web and nginx"))
            for step in steps["values"]:
                if step["pipeline"]["uuid"] != uid or not successful(step):
                    return False
                required.remove(step["name"])
            return not required and not steps.get("next")
        except (KeyError, TypeError, ValueError, AttributeError):
            return False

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
