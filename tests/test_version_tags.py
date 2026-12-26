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


@pytest.mark.parametrize("problem", [None, "moved", "wrong-commit", "offline"])
async def test_history_peels_only_visible_stable_tags_and_checks_commit_dates(settings, problem):
    settings.github_token = SecretStr("test")
    repo = Repository.parse("https://github.com/inessa13/davo-tools")
    root = "/repos/inessa13/davo-tools"
    refs = []

    def respond(req):
        path = req.url.path.removeprefix(root)
        if path == "/tags":
            if req.url.params.get("page") == "2":
                return httpx.Response(200, json=[{"name": "v1.10.0", "commit": {"sha": A}}])
            link = 'https://api.github.com/repositories/123/tags?per_page=100&page=2'
            names = ["1.9.3", "v20.0.0-rc1", "test", "v01.2.3", "v1.9.0", "v1.8.0"]
            return httpx.Response(200, json=[{"name": tag, "commit": {"sha": B}} for tag in names],
                                  headers={"Link": f'<{link}>; rel="next"'})
        if path.startswith("/git/ref/tags/"):
            name = path.rsplit("/", 1)[1]
            refs.append(name)
            target = dict(type="tag", sha=C) if name == "v1.10.0" else dict(type="commit", sha=B)
            return httpx.Response(200, json=dict(ref=f"refs/tags/{name}", object=target))
        if path == f"/git/tags/{C}":
            return httpx.Response(200, json=dict(sha=C, object=dict(type="commit", sha=B if problem == "moved" else A)))
        assert path in (f"/commits/{A}", f"/commits/{B}")
        if problem == "offline":
            return httpx.Response(503)
        return httpx.Response(200, json=dict(sha=C if problem == "wrong-commit" else path.split("/")[-1],
                                             commit=dict(committer=dict(date="2026-12-26T22:22:00+03:00"))))

    adapter = provider_for(repo, settings, transport=httpx.MockTransport(respond))
    if problem:
        with pytest.raises(ProviderError):
            await adapter.tag_history()
        return
    entries, total = await adapter.tag_history(limit=2)
    assert refs == ["v1.10.0", "v1.9.0"] and total == 3
    assert [(item.tag, item.sha, item.date.hour) for item in entries] == [("v1.10.0", A, 19), ("v1.9.0", B, 19)]
