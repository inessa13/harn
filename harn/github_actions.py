"""Current PR workflow evidence and single-attempt failed-job retries."""

import asyncio
import re
from dataclasses import asdict, dataclass

import httpx

from .git_urls import Host, Repository
from .interfaces import Blocked, Failure, ProviderError, PullState
from .provider_http import api_client, request


def supported(repository):
    repo = Repository.parse(repository)
    return repo.host == Host.GITHUB and repo.path in {"inessa13/harn", "inessa13/davo-tools"}


@dataclass(frozen=True)
class Run:
    workflow: int
    id: int
    attempt: int
    conclusion: str | None


def positive(value):
    if type(value) is not int or value <= 0:
        raise ValueError
    return value


async def current(api, live):
    """Select one newest run per workflow. A head alone can belong to several PRs."""
    pr = live.pr
    if (not live.current_base or pr.state != PullState.OPEN or pr.repository != api.repository
            or not supported(pr.repository.url)):
        raise Blocked("Cannot establish current GitHub Actions inputs.")
    latest = {}
    try:
        for page in range(1, 11):
            data = await api._read("actions/runs", params={
                "event": "pull_request", "head_sha": pr.sha, "per_page": 100, "page": page})
            items = data["workflow_runs"]
            for item in items:
                if (item["event"] != "pull_request" or item["head_sha"] != pr.sha
                        or item["head_branch"] != pr.source or not any(
                            p["number"] == pr.number and p["head"]["sha"] == pr.sha
                            and p["head"]["ref"] == pr.source and p["base"]["sha"] == live.master
                            and p["base"]["ref"] == pr.target for p in item["pull_requests"])):
                    continue
                run = Run(positive(item["workflow_id"]), positive(item["id"]), positive(item["run_attempt"]),
                          item["conclusion"] if item["status"] == "completed" else None)
                old = latest.get(run.workflow)
                if not old or (run.id, run.attempt) > (old.id, old.attempt):
                    latest[run.workflow] = run
            if len(items) < 100 or data.get("total_count") == page * 100:
                return latest
        raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ProviderError(Host.GITHUB, "Actions runs", Failure.MALFORMED) from None


def safe(text):
    if re.search(r"(?i)secret|passw|authorization|bearer|credential|token|api.?key|private.?key|"
                 r"gh[pousr]_|github_pat_|AKIA|://|@|[A-Za-z0-9+/]{28,}|\*\*\*", text):
        return "[redacted]"
    return "".join(c for c in text if c.isprintable())[:180]


def extract(log):
    """Retain test identifiers, error categories and counts, never arbitrary log lines."""
    lines = []
    for line in log.splitlines():
        line = re.sub(r"\x1b\[[0-9;]*m", "", line[:1500])
        line = re.sub(r"^\d{4}-\d\d-\d\dT[\d:.]+Z\s+", "", line)
        if match := re.match(r"(?:FAILED|ERROR) ([\w./:-]+)(?:\[[\w.-]+\])?", line):
            lines.append(safe(match[1]))
        if match := re.search(r"\b(\w+(?:Error|Exception)):", line):
            reason = safe(match[1])
            if value := re.search(r"assert '(\[[a-zA-Z0-9_-]{1,24}\])' not in ", line):
                reason += f" · Unexpected {safe(value[1])} in output"
            lines.append(reason)
        if re.match(r"^=+ \d+ (failed|passed|error)", line):
            counts = re.findall(r"\b\d+ (?:passed|failed|errors?|skipped)\b", line)
            if counts:
                lines.append(" · ".join(counts))
    return "\n".join(dict.fromkeys(lines[-12:]))[:1200]


async def job_log(api, job_id):
    """Read only the tail of a bounded download. Never send API credentials to storage."""
    async with api_client(Host.GITHUB, "job logs", api.settings, api.transport) as client:
        reply = await request(client, Host.GITHUB, "job logs", f"{api.root}/actions/jobs/{job_id}/logs",
                              expected_status=302)
        url = httpx.URL(reply.headers["location"])
    if (url.scheme != "https" or url.userinfo or url.port or
            not url.host.endswith((".blob.core.windows.net", ".actions.githubusercontent.com"))):
        return ""
    async with httpx.AsyncClient(transport=api.transport, trust_env=False, follow_redirects=False) as client:
        async with client.stream("GET", url) as response:
            if response.status_code != 200:
                return ""
            tail = bytearray()
            size = 0
            async for chunk in response.aiter_bytes(65536):
                size += len(chunk)
                if size > 8 * 1024 * 1024:
                    break
                tail.extend(chunk)
                del tail[:-262144]
            return extract(tail.decode(errors="replace"))


async def diagnose(api, live, run):
    failure = dict(**asdict(run), head=live.pr.sha, master=live.master, number=live.pr.number,
                   url=f"https://github.com/{api.repository.path}/actions/runs/{run.id}", jobs=[])
    try:
        async with asyncio.timeout(10):
            data = await api._read(f"actions/runs/{run.id}/attempts/{run.attempt}/jobs", params={"per_page": 100})
            for job in data["jobs"]:
                if (job["run_id"] != run.id or job["run_attempt"] != run.attempt or job["head_sha"] != live.pr.sha
                        or job["status"] != "completed" or job["conclusion"] not in ("failure", "timed_out")):
                    continue
                info = dict(name=safe(job["name"]), excerpt="")
                failure["jobs"].append(info)
                try:
                    info["excerpt"] = await job_log(api, positive(job["id"]))
                except (ProviderError, httpx.HTTPError, httpx.InvalidURL, OSError, KeyError, ValueError):
                    pass
                if len(failure["jobs"]) == 3:
                    break
    except (ProviderError, KeyError, TypeError, ValueError, TimeoutError):
        pass
    return failure


class Failed(Blocked):
    def __init__(self, evidence):
        super().__init__("GitHub Actions failed. Open /details to fix or retry CI.")
        self.evidence = evidence


async def evaluate(api, live, runs):
    for run in runs.values():
        if run.conclusion in ("failure", "timed_out"):
            evidence = await diagnose(api, live, run)
            evidence["workflows"] = sorted(runs)
            raise Failed(evidence)
    if any(r.conclusion not in (None, "success", "skipped", "neutral") for r in runs.values()):
        raise Blocked("GitHub Actions stopped or requires attention. Review the PR checks.")
    return bool(runs) and all(r.conclusion for r in runs.values()) and any(
        r.conclusion == "success" for r in runs.values())


async def retry(api, run):
    async with api_client(Host.GITHUB, "retry CI", api.settings, api.transport) as client:
        await request(client, Host.GITHUB, "retry CI", f"{api.root}/actions/runs/{positive(run.id)}/rerun-failed-jobs",
                      payload={})
