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
