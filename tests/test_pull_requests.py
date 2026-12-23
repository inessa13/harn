import json

import httpx
import pytest
from pydantic import SecretStr

from harn.git_providers import PullState, provider_for
from harn.git_urls import Host, Repository
from harn.provider_http import Failure, ProviderError

pytestmark = pytest.mark.asyncio
SOURCE = "ai/task-42"
TARGET = "develop"
SHA = "a" * 40
APPROVAL = "https://bitbucket.org/team/meta/commits/" + "b" * 40
BODY = f"Approved specification: {APPROVAL}"


@pytest.fixture(params=list(Host))
def host(request):
    return request.param


@pytest.fixture
def adapter(host, settings):
    settings.github_token = SecretStr("gh-token")
    settings.bitbucket_email = SecretStr("user@example.org")
    settings.bitbucket_api_token = SecretStr("bb-token")
    repo = Repository.parse(f"git@{host}:team/api.git")

    def build(handler):
        return provider_for(repo, settings, transport=httpx.MockTransport(handler))
    return build


def collection(host):
    if host == Host.GITHUB:
        return "https://api.github.com/repos/team/api/pulls"
    return "https://api.bitbucket.org/2.0/repositories/team/api/pullrequests"


def page(host, items, link=None):
    if host == Host.GITHUB:
        headers = {"Link": f'<{link}>; rel="next", <{link}>; rel="last"'} if link else {}
        return httpx.Response(200, json=items, headers=headers)
    result = {"values": items}
    if link is not None:
        result["next"] = link
    return httpx.Response(200, json=result)


def item(host, *, source=SOURCE, target=TARGET, src="team/api", dst="team/api",
         number=5, sha=SHA, url=None, state="open", body=BODY):
    if host == Host.GITHUB:
        return {
            "head": {"repo": {"full_name": src}, "ref": source, "sha": sha},
            "base": {"repo": {"full_name": dst}, "ref": target},
            "html_url": url or f"https://github.com/team/api/pull/{number}", "number": number,
            "state": "closed" if state == "merged" else state, "body": body,
            "merged_at": "2026-01-02T00:00:00Z" if state == "merged" else None,
        }
    return {
        "source": {"repository": {"full_name": src}, "branch": {"name": source}, "commit": {"hash": sha}},
        "destination": {"repository": {"full_name": dst}, "branch": {"name": target}},
        "links": {"html": {"href": url or f"https://bitbucket.org/team/api/pull-requests/{number}"}},
        "id": number, "state": "DECLINED" if state == "closed" else state.upper(), "description": body,
    }


@pytest.mark.parametrize("approval", [APPROVAL, "https://github.com/team/meta/commit/" + "b" * 40])
async def test_create_and_find_across_pages(adapter, host, approval):
    description = f"Approved specification: {approval}"
    pr = item(host, body=description)
    methods = []

    def respond(req):
        methods.append(req.method)
        assert str(req.url).split("?")[0] == collection(host)
        if req.method == "POST":
            if host == Host.GITHUB:
                assert json.loads(req.content) == {
                    "head": SOURCE, "base": TARGET, "title": "Task 42", "body": description,
                }
            else:
                assert json.loads(req.content) == {
                    "source": {"branch": {"name": SOURCE}}, "destination": {"branch": {"name": TARGET}},
                    "title": "Task 42", "description": description,
                }
            return httpx.Response(201, json=pr)
        if host == Host.GITHUB:
            assert req.url.params["head"] == "team:" + SOURCE
            assert req.url.params["base"] == TARGET
            assert req.url.params["state"] == "all"
        else:
            assert set(req.url.params.get_list("state")) == {"OPEN", "MERGED", "DECLINED", "SUPERSEDED"}
        if "page" not in req.url.params:
            others = [item(host, src="fork/api"), item(host, dst="team/other"),
                      item(host, target="main"), item(host, source="ai/task-420")]
            return page(host, others, collection(host) + "?page=2")
        assert req.url.params["page"] == "2"
        return page(host, [pr])

    created = await adapter(respond).create_pull_request(SOURCE, TARGET, "Task 42", approval)
    found = await adapter(respond).find_pull_request(SOURCE, TARGET)
    assert created == found
    assert (found.source, found.target, found.sha, found.state) == (SOURCE, TARGET, SHA, PullState.OPEN)
    assert found.repository.host == host and found.repository.path == "team/api"
    assert found.number == 5 and found.description == description
    path = "pull" if host == Host.GITHUB else "pull-requests"
    assert found.url == f"https://{host}/team/api/{path}/5"
    assert methods == ["POST", "GET", "GET"]


@pytest.mark.parametrize("state", ["closed", "merged", None])
async def test_terminal_or_absent_is_distinct(host, adapter, state):
    def respond(req):
        assert req.method == "GET"
        return page(host, [] if state is None else [item(host, state=state)])

    found = await adapter(respond).find_pull_request(SOURCE, TARGET)
    if state is None:
        assert found is None
    else:
        assert found.state == PullState(state)


async def test_load_details(host, adapter):
    def respond(req):
        assert req.method == "GET"
        if req.url.path.endswith("/5"):
            return httpx.Response(200, json=item(host))
        return page(host, [{"id": 5, "number": 5}])

    assert (await adapter(respond).find_pull_request(SOURCE, TARGET)).sha == SHA


@pytest.mark.parametrize("case,expected", [
    ("duplicates", Failure.AMBIGUOUS), ("bad page", Failure.MALFORMED),
    ("unavailable", Failure.DENIED), ("offsite", Failure.MALFORMED), ("cycle", Failure.MALFORMED),
])
async def test_incomplete_or_ambiguous_read(host, adapter, case, expected):
    calls = []

    def respond(req):
        calls.append(req.method)
        if len(calls) == 1:
            link = {"offsite": "https://example.org/secret?page=2",
                    "cycle": collection(host) + "?page=1"}.get(case, collection(host) + "?page=2")
            return page(host, [item(host)], link)
        if case == "duplicates":
            return page(host, [item(host, number=6)])
        if case == "bad page":
            return httpx.Response(200, text="raw-private")
        return httpx.Response(404)

    with pytest.raises(ProviderError) as error:
        await adapter(respond).find_pull_request(SOURCE, TARGET)
    assert error.value.kind == expected
    assert calls == ["GET"] * (1 if case in {"offsite", "cycle"} else 2)


@pytest.mark.parametrize("invalid", [
    {"number": 0}, {"number": True}, {"sha": "short"}, {"body": 7},
    {"url": "https://example.org/team/api/pull/5"}, {"url": "https://github.com/other/api/pull/5"},
    {"url": "https://bitbucket.org/team/api/pull-requests/6"}, {"state": "unknown"},
])
async def test_invalid_response_is_not_absence(host, adapter, invalid):
    def respond(req):
        assert req.method == "GET"
        return page(host, [item(host, **invalid)])

    with pytest.raises(ProviderError) as error:
        await adapter(respond).find_pull_request(SOURCE, TARGET)
    assert error.value.kind == Failure.MALFORMED


@pytest.mark.parametrize("failure", ["timeout", "server", "malformed", "fork", "target", "body", "duplicate"])
async def test_no_blind_repost(host, adapter, failure, caplog):
    methods = []

    def respond(req):
        methods.append(req.method)
        if req.method == "GET":
            return page(host, [item(host)])
        if failure == "timeout":
            raise httpx.ReadTimeout("raw-private")
        if failure in {"server", "duplicate"}:
            return httpx.Response(500 if failure == "server" else 422, text="raw-private")
        if failure == "malformed":
            return httpx.Response(201, text="raw-private")
        values = {"fork": {"src": "other/api"}, "target": {"target": "main"}, "body": {"body": "raw-private"}}
        return httpx.Response(201, json=item(host, **values[failure]))

    with pytest.raises(ProviderError) as error:
        await adapter(respond).create_pull_request(SOURCE, TARGET, "Task 42", APPROVAL)
    assert error.value.kind == (Failure.CONFLICT if failure == "duplicate" else Failure.UNCERTAIN)
    assert "raw-private" not in str(error.value) + caplog.text
    assert (await adapter(respond).find_pull_request(SOURCE, TARGET)).number == 5
    assert methods == ["POST", "GET"]


async def test_require_immutable_link(adapter):
    with pytest.raises(ProviderError) as error:
        await adapter(lambda _: pytest.fail("Unexpected POST")).create_pull_request(
            SOURCE, TARGET, "Task 42", "https://github.com/team/meta/tree/main")
    assert error.value.kind == Failure.CONFLICT


@pytest.mark.parametrize("matches", [0, 1, 2])
async def test_open_task_pr_across_pages(adapter, host, matches):
    def respond(req):
        assert req.method == "GET"
        assert req.url.params.get_list("state") == ["open" if host == Host.GITHUB else "OPEN"]
        if "page" not in req.url.params:
            others = [item(host, target="master", state="closed"), item(host, target="master", src="fork/api"),
                      item(host, target="master", source="ai/task-420"), item(host, target="develop")]
            if matches == 2:
                others.append(item(host, target="master", number=8))
            return page(host, others, collection(host) + "?page=2")
        return page(host, [item(host, target="master", number=9, body="")] if matches else [])

    api = adapter(respond)
    if matches == 2:
        with pytest.raises(ProviderError) as exc:
            await api.find_pull_request(SOURCE, "master", open_only=True)
        assert exc.value.kind == Failure.AMBIGUOUS
    else:
        pr = await api.find_pull_request(SOURCE, "master", open_only=True)
        assert (pr.number if pr else None) == (9 if matches else None)
