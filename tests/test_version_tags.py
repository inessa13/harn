import httpx
import pytest
from pydantic import SecretStr

from harn.git_providers import provider_for
from harn.git_urls import Repository
from harn.interfaces import Failure, ProviderError
from tests.test_releases import A, B, C

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("github", [True, False])
async def test_exact_version_tags_on_later_pages(settings, github):
    settings.github_token = SecretStr("api_secret")
    settings.bitbucket_email = SecretStr("operator@example.org")
    settings.bitbucket_api_token = SecretStr("repo_secret")
    repo = Repository.parse(f"https://{'github.com' if github else 'bitbucket.org'}/team/app")
    path = "/repos/team/app/tags" if github else "/2.0/repositories/team/app/refs/tags"
    tag_object = "d" * 40
    non_commit = "e" * 40
    calls = []

    def entry(name, sha, kind="commit"):
        return (dict(name=name, commit=dict(sha=sha)) if github
                else dict(name=name, target=dict(type=kind, hash=sha)))

    def respond(req):
        calls.append(req)
        assert req.method == "GET" and req.url.host == "api." + repo.host
        if req.url.path == path:
            page = req.url.params.get("page")
            params = "per_page" if github else "pagelen"
            assert req.url.params[params] == "100"
            if page is None:
                entries = [entry("v1.9.0", A), entry("v9.0.0", B), entry("v1.2.3-rc1", A)]
                link = f"https://{req.url.host}{path}?{params}=100&page=2"
                return (httpx.Response(200, json=entries, headers={"Link": f'<{link}>; rel="next"'}) if github
                        else httpx.Response(200, json=dict(values=entries, next=link)))
            assert page == "2"
            entries = [entry("v1.10.0", A), entry("v99.0.0", non_commit, "tree")]
            return httpx.Response(200, json=entries if github else dict(values=entries))
        if req.url.path == f"/repos/team/app/git/tags/{tag_object}":
            return httpx.Response(200, json=dict(sha=tag_object, object=dict(type="commit", sha=A)))
        name = req.url.path.split("/git/ref/tags/")[1]
        kind, sha = {"v1.9.0": ("commit", A), "v1.10.0": ("tag", tag_object),
                     "v99.0.0": ("tree", non_commit)}[name]
        return httpx.Response(200, json=dict(ref=f"refs/tags/{name}", object=dict(sha=sha, type=kind)))

    adapter = provider_for(repo, settings, transport=httpx.MockTransport(respond))
    assert await adapter.version_tags({A, C, non_commit}) == {A: "v1.10.0"}
    assert sum(req.url.path == path for req in calls) == 2


@pytest.mark.parametrize("github", [True, False])
async def test_failed_page_is_not_verified_absence(settings, github):
    settings.github_token = SecretStr("api_secret")
    settings.bitbucket_email = SecretStr("operator@example.org")
    settings.bitbucket_api_token = SecretStr("repo_secret")
    repo = Repository.parse(f"https://{'github.com' if github else 'bitbucket.org'}/team/app")

    def respond(req):
        if req.url.params.get("page"):
            return httpx.Response(503)
        link = str(req.url.copy_merge_params({"page": "2"}))
        return (httpx.Response(200, json=[], headers={"Link": f'<{link}>; rel="next"'}) if github
                else httpx.Response(200, json=dict(values=[], next=link)))

    adapter = provider_for(repo, settings, transport=httpx.MockTransport(respond))
    with pytest.raises(ProviderError) as error:
        await adapter.version_tags({A})
    assert error.value.kind == Failure.TRANSPORT
