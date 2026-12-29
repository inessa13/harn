import json

import httpx
import pytest
from pydantic import SecretStr

from harn.git_providers import provider_for
from harn.git_urls import Repository
from harn.interfaces import Failure, ProviderError, PullState
from tests.test_releases import A, B, C

pytestmark = pytest.mark.asyncio


class Remote:
    def __init__(self, github):
        self.github = github
        self.repo = Repository.parse(f"https://{'github.com' if github else 'bitbucket.org'}/team/app")
        self.writes = []
        self.source = "team/app"
        self.base = A
        self.merged = False
        self.ready = True
        self.status = 200
        self.parents = [A, B]
        self.tip = A
        self.target = "master"

    def pull(self):
        if self.github:
            return dict(number=7, html_url=self.repo.url + "/pull/7", state="closed" if self.merged else "open",
                        merged=self.merged, mergeable=self.ready, mergeable_state="clean", merge_commit_sha=C, body="",
                        head=dict(repo=dict(full_name=self.source), ref="ai/task-8", sha=B),
                        base=dict(repo=dict(full_name=self.repo.path), ref=self.target, sha=self.base))

        def ref(repo, branch, sha):
            return dict(repository=dict(full_name=repo), branch=dict(name=branch), commit=dict(hash=sha))

        return dict(id=7, links=dict(html=dict(href=self.repo.url + "/pull-requests/7")),
                    state="MERGED" if self.merged else "OPEN", merge_commit=dict(hash=C), description="",
                    source=ref(self.source, "ai/task-8", B), mergeable=self.ready,
                    destination=ref(self.repo.path, self.target, self.base))

    def __call__(self, req):
        path = req.url.path
        assert req.url.host == "api." + self.repo.host
        assert "git_secret" not in str(req.url)
        if self.github:
            assert req.headers["authorization"] == ("Bearer git_secret" if req.method == "PUT" else "Bearer api_secret")
        else:
            assert req.headers["authorization"] == "Bearer another_secret"
        if req.method != "GET":
            self.writes.append(req)
            assert path.endswith("/7/merge")
            assert req.method == ("PUT" if self.github else "POST")
            assert json.loads(req.content) == (dict(merge_method="merge", sha=self.pull()["head"]["sha"]) if self.github
                                               else dict(merge_strategy="merge_commit"))
            if self.status == 0:
                raise httpx.ReadTimeout("git_secret")
            return httpx.Response(self.status, json=dict(merged=True, sha=C, merge_commit=dict(hash=C)),
                                  headers={"Location": "https://other.example/git_secret"})
        if path.endswith("/7"):
            return httpx.Response(200, json=self.pull())
        if path.endswith("/master"):
            return httpx.Response(200, json=dict(name="master", commit=dict(sha=self.tip), target=dict(hash=self.tip)))
        if path.endswith("/" + C):
            return httpx.Response(200, json=dict(hash=C, sha=C, parents=[dict(sha=p, hash=p) for p in self.parents]))
        if "/compare/" in path or "/merge-base/" in path:
            return httpx.Response(200, json=dict(merge_base_commit=dict(sha=A), hash=A))
        raise AssertionError(path)


@pytest.fixture(params=[True, False])
def remote(request, settings, tmp_path):
    r = Remote(request.param)
    settings.github_git_token_path = tmp_path / "credential"
    settings.github_git_token_path.write_text("git_secret\n")
    settings.github_token = SecretStr("api_secret")
    settings.bitbucket_api_token = SecretStr("another_secret")
    r.provider = provider_for(r.repo, settings, transport=httpx.MockTransport(r))
    return r


async def test_inspect_merge(remote, settings):
    api = remote.provider
    remote.source = "fork/app"
    with pytest.raises(ProviderError):
        await api.inspect_pull(7)
    remote.source = "team/app"
    checked = await api.inspect_pull(7)
    for field, value in (("target", "develop"), ("base", B), ("ready", False)):
        previous = getattr(remote, field)
        setattr(remote, field, value)
        with pytest.raises(ProviderError):
            await api.merge(checked)
        setattr(remote, field, previous)
    if remote.github:
        settings.github_git_token_path.unlink()
        with pytest.raises(ProviderError, match="credentials"):
            await api.merge(checked)
        settings.github_git_token_path.write_text("git_secret")
    assert not remote.writes
    assert await api.merge(checked) == C
    assert len(remote.writes) == 1
    remote.merged = True
    remote.tip = C
    evidence = await api.inspect_pull(7)
    assert evidence.merge == C and evidence.pr.state == PullState.MERGED
    assert await api.parents(C) == [A, B]
    assert await api.ancestor(A, C) and not await api.ancestor(B, C)


@pytest.mark.parametrize("status", [0, 307, 403, 405, 409, 500])
async def test_merge_refusal(remote, status):
    remote.status = status
    with pytest.raises(ProviderError) as exc:
        await remote.provider.merge(await remote.provider.inspect_pull(7))
    assert (exc.value.kind == Failure.UNCERTAIN) == (status in (0, 307, 500))
    assert len(remote.writes) == 1 and "secret" not in str(exc.value)


async def test_async_merge(remote):
    if not remote.github:
        remote.status = 202
        assert await remote.provider.merge(await remote.provider.inspect_pull(7)) is None


@pytest.mark.parametrize("common,behind,ahead,expected", [
    (C, 10, 1, (10, 1)),
    (A, 0, 2, (0, 2)),
    (B, 3, 0, (3, 0)),
    (A, None, 1, None),
    (C, True, 1, None),
    (C, 1, -1, None),
    (A, 1, 1, None),
])
async def test_github_preview_comparison(settings, common, behind, ahead, expected):
    calls = []

    def respond(req):
        calls.append(req.url.path)
        return httpx.Response(200, json=dict(merge_base_commit=dict(sha=common), behind_by=behind, ahead_by=ahead))

    settings.github_token = SecretStr("api_secret")
    api = provider_for(Remote(True).repo, settings, transport=httpx.MockTransport(respond))
    assert await api.compare(A, B, counts=True) == (common == A, expected)
    assert calls == [f"/repos/team/app/compare/{A}...{B}"]


async def test_identical_preview_revisions(remote):
    assert await remote.provider.compare(A, A, counts=True) == (True, (0, 0))


@pytest.mark.parametrize("failure", [None, "read", "cycle", "host", "filter", "malformed", "ancestry"])
async def test_bitbucket_preview_pages(settings, failure):
    requests = []

    def respond(req):
        if "/merge-base/" in req.url.path:
            return httpx.Response(200, json=dict(hash=None if failure == "ancestry" else C))
        assert req.url.path == "/2.0/repositories/team/app/commits"
        assert req.url.host == "api.bitbucket.org" and req.method == "GET"
        params = req.url.params
        include, exclude = params["include"], params["exclude"]
        assert (include, exclude) in [(A, B), (B, A)]
        requests.append((include, params.get("page")))
        if include == B:
            return httpx.Response(200, json=dict(values=[dict(hash=B)]))
        if "page" in params:
            if failure == "read":
                return httpx.Response(503)
            if failure == "malformed":
                return httpx.Response(200, json=dict(values=[{}]))
            return httpx.Response(200, json=dict(values=[dict(hash=C)]))
        link = req.url.copy_set_param("page", "opaque+cursor")
        if failure == "cycle":
            link = req.url
        if failure == "host":
            link = link.copy_with(host="other.example")
        if failure == "filter":
            link = link.copy_set_param("include", C)
        return httpx.Response(200, json=dict(values=[dict(hash=A)], next=str(link)))

    settings.bitbucket_api_token = SecretStr("api_secret")
    api = provider_for(Remote(False).repo, settings, transport=httpx.MockTransport(respond))
    if failure == "ancestry":
        with pytest.raises(ProviderError, match="ancestry"):
            await api.compare(A, B, counts=True)
        assert not requests
        return
    assert await api.compare(A, B, counts=True) == (False, None if failure else (2, 1))
    if not failure:
        assert requests == [(A, None), (A, "opaque+cursor"), (B, None)]
    elif failure in ("cycle", "host", "filter"):
        assert requests == [(A, None)]


@pytest.mark.parametrize("case", [
    "passed", "missing", "failed", "pending", "old_head", "old_base", "other_pr", "old_attempt", "other_job",
])
async def test_version_check_for_pinned_pull(settings, case):
    remote = Remote(True)
    settings.github_token = SecretStr("api_secret")
    run = dict(id=123, run_attempt=2, event="pull_request", path=".github/workflows/release-version.yml",
               display_title=f"Release version {B} on {A}", head_sha=B, status="completed", conclusion="success",
               pull_requests=[dict(number=7, head=dict(sha=B), base=dict(ref="master", sha=A))])
    job = dict(run_id=123, run_attempt=2, head_sha=B, status="completed", conclusion="success", name="Check release version")
    if case == "failed":
        job["conclusion"] = "failure"
    if case == "pending":
        run["status"] = "queued"
    if case == "old_head":
        job["head_sha"] = C
    if case == "old_base":
        run["display_title"] = f"Release version {B} on {C}"
    if case == "other_pr":
        run["pull_requests"][0]["number"] = 8
    if case == "old_attempt":
        job["run_attempt"] = 1
    if case == "other_job":
        job["name"] = "Tests"

    def respond(request):
        if request.url.path.endswith("/workflows/release-version.yml/runs"):
            assert request.url.params["head_sha"] == B
            return httpx.Response(200, json=dict(workflow_runs=[] if case == "missing" else [run]))
        if request.url.path.endswith("/runs/123/attempts/2/jobs"):
            return httpx.Response(200, json=dict(jobs=[job]))
        return remote(request)

    api = provider_for(remote.repo, settings, transport=httpx.MockTransport(respond))
    assert await api.release_version_passed(await api.inspect_pull(7)) == (case == "passed")


@pytest.mark.parametrize("case", ["passed", "failed", "old-base", "other-pr", "other-repo", "other-head",
                                  "missing", "step-failed", "running", "no-run", "ambiguous", "wrong-prefix", "uuid", "pending-step"])
@pytest.mark.parametrize("ws2", [False, True, "proxy"])
async def test_bitbucket_short_revisions_and_release_pipeline(settings, case, ws2):
    remote = Remote(False)
    if ws2:
        remote.repo = Repository.parse("https://bitbucket.org/davo/" + ("reverse-proxy" if ws2 == "proxy" else "ws2"))
        remote.source = remote.repo.path
    uid = "{12345678-1234-1234-1234-123456789abc}"
    success = dict(name="COMPLETED", result=dict(name="SUCCESSFUL"))
    failed = dict(name="COMPLETED", result=dict(name="FAILED"))
    target = dict(type="pipeline_pullrequest_target", selector=dict(type="pull-requests"),
                  source="ai/task-8", destination="master", pullrequest=dict(id=7),
                  commit=dict(hash=B), destination_commit=dict(hash=A[:12]))
    run = dict(target=target, state=success, uuid=uid, repository=dict(full_name=remote.repo.path))
    names = ["Check release version", "Django tests", "Build web and nginx"]
    if ws2 == "proxy":
        names = ["Check release version", "Validate Caddy and run shell tests"]
    elif ws2:
        names = ["Check release version", "PostgreSQL and Redis integration tests"]
    steps = [dict(name=name, state=success, pipeline=dict(uuid=uid)) for name in names]
    if case == "old-base":
        target["destination_commit"]["hash"] = C[:12]
    if case == "other-pr":
        target["pullrequest"]["id"] = 8
    if case == "other-head":
        target["commit"]["hash"] = C
    if case == "other-repo":
        run["repository"]["full_name"] = "fork/app"
    if case == "missing":
        steps.pop()
    if case == "uuid":
        steps[-1]["pipeline"]["uuid"] = "other"
    if case == "pending-step":
        steps[-1]["state"] = dict(name="IN_PROGRESS")
    if case == "step-failed":
        steps[0]["state"] = failed

    def respond(req):
        path = req.url.path
        if "/commit/" in path:
            prefix = path.split("/")[-1]
            if case == "ambiguous":
                return httpx.Response(409)
            sha, = (v for v in (A, B, C) if v.startswith(prefix))
            return httpx.Response(200, json=dict(hash=C if case == "wrong-prefix" else sha))
        if path.endswith("/7"):
            pr = remote.pull()
            pr["source"]["commit"]["hash"] = B[:12]
            pr["destination"]["commit"]["hash"] = A[:12]
            pr["merge_commit"]["hash"] = C[:12]
            return httpx.Response(200, json=pr)
        if path.endswith("/pipelines"):
            assert req.url.params["sort"] == "-created_on"
            runs = [] if case == "no-run" else [run]
            if case in ("failed", "running"):
                runs.insert(0, dict(run, state=failed if case == "failed" else dict(name="IN_PROGRESS")))
            return httpx.Response(200, json=dict(values=runs))
        if path.endswith(f"/{uid}/steps"):
            return httpx.Response(200, json=dict(values=steps))
        return remote(req)

    settings.bitbucket_api_token = SecretStr("another_secret")
    api = provider_for(remote.repo, settings, transport=httpx.MockTransport(respond))
    if case in ("ambiguous", "wrong-prefix"):
        with pytest.raises(ProviderError):
            await api.inspect_pull(7)
        return
    live = await api.inspect_pull(7)
    assert live.pr.sha == B and live.destination == A
    assert await api.release_version_passed(live) == (case == "passed")
    remote.merged = True
    assert (await api.inspect_pull(7)).merge == C
