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
            assert req.headers["authorization"].startswith("Basic ")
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
    settings.bitbucket_email = SecretStr("test@example.org")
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

    settings.bitbucket_email = SecretStr("test@example.org")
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
