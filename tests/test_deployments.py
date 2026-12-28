import json
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from harn.deployments import Deployments, current
from harn.git_urls import Repository
from harn.interfaces import Failure, ProviderError
from tests.fixtures import GIT_URLS

pytestmark = pytest.mark.asyncio
A, B = "a" * 40, "b" * 40
DATE = "2026-12-20T15:00:00Z"


@pytest.fixture
def provider(settings):
    settings.github_token = SecretStr("test")
    settings.bitbucket_email = SecretStr("member@example.org")
    settings.bitbucket_api_token = SecretStr("test")
    return lambda alias, respond: Deployments(Repository.parse(GIT_URLS[alias]), settings, httpx.MockTransport(respond))


async def test_github_history_and_run(provider):
    def respond(req):
        path = req.url.path
        assert req.headers["X-GitHub-Api-Version"] == "2026-03-10"
        if path.endswith("/deployments"):
            assert req.url.params["environment"] == "staging"
            items = [{"environment": "staging", "id": i, "sha": sha, "created_at": DATE}
                     for i, sha in enumerate([A, B, B], 1)]
            if "page" not in req.url.params:
                link = '<https://api.github.com/repositories/1/deployments?environment=staging&page=2>; rel="next"'
                return httpx.Response(200, json=items[1:][::-1], headers={"Link": link})
            return httpx.Response(200, json=items[:1])
        if path.endswith("/statuses"):
            states = {"1": ["inactive", "success"], "2": ["success"], "3": ["failure"]}
            return httpx.Response(200, json=[{"state": v} for v in states[path.split("/")[-2]]])
        if path == "/repos/example/api":
            return httpx.Response(200, json={"default_branch": "master"})
        if path.endswith("/actions/workflows/deploy.yml/dispatches"):
            assert json.loads(req.content) == {"inputs": {"version": A}, "ref": "master"}
            return httpx.Response(200, json={"workflow_run_id": 999})
        assert path.endswith("/actions/runs/999")
        return httpx.Response(200, json={"status": "completed", "conclusion": "success"})

    api = provider("api", respond)
    history = await api.history(limit=11)
    assert [r.state for r in history] == ["failure", "success", "success"]
    assert current(history).sha == B
    run = await api.dispatch(A)
    assert run.url == "https://github.com/example/api/actions/runs/999"
    assert await api.result(run.id) == "success"


async def test_bitbucket_environment_uuid_and_paginated_history(provider):
    uuid = str(uuid4())

    def respond(req):
        path = req.url.path
        if path.endswith("/environments"):
            return httpx.Response(200, json={"values": [{"uuid": "env", "name": "staging"}]})
        if path.endswith("/deployments"):
            item = {"uuid": "1", "environment": {"uuid": "env"},
                    "state": {"name": "COMPLETED", "status": {"name": "SUCCESSFUL"}, "completion_date": DATE},
                    "release": {"commit": {"hash": A, "message": "First release"}}}
            if "page" not in req.url.params:
                return httpx.Response(200, json={"values": [item, {"environment": {"name": "production"}}],
                                                 "next": f"https://api.bitbucket.org{path}?page=2"})
            item["uuid"] = "2"
            item["state"]["completion_date"] = "2026-12-21T15:00:00Z"
            item["state"]["status"]["name"] = "FAILED"
            item["release"]["commit"]["hash"] = B
            return httpx.Response(200, json={"values": [item]})
        if path == "/2.0/repositories/example/ui":
            return httpx.Response(200, json={"mainbranch": {"name": "main"}})
        if path.endswith("/pipelines"):
            assert json.loads(req.content)["target"] == {
                "ref_name": "main", "type": "pipeline_ref_target", "ref_type": "branch",
                "selector": {"type": "custom", "pattern": "deploy"}, "commit": {"type": "commit", "hash": A}}
            return httpx.Response(201, json={"uuid": "{" + uuid + "}", "build_number": 10})
        assert path.endswith("/pipelines/{" + uuid + "}")
        return httpx.Response(200, json={"state": {"name": "COMPLETED", "result": {"name": "FAILED"}}})

    api = provider("ui", respond)
    history = await api.history()
    assert [r.state for r in history] == ["failure", "success"]
    assert current(history).sha == A
    run = await api.dispatch(A)
    assert run.url == "https://bitbucket.org/example/ui/pipelines/results/10"
    assert await api.result(run.id) == "failure"


@pytest.mark.parametrize("alias", ["api", "ui"])
async def test_permission_error_and_no_retry_on_lost_dispatch_response(provider, alias):
    posts = []

    def respond(req):
        if req.method == "POST":
            posts.append(req)
            raise httpx.ReadTimeout("unknown outcome")
        if req.url.path.endswith("/deployments"):
            return httpx.Response(403)
        return httpx.Response(200, json={"default_branch": "master", "mainbranch": {"name": "main"}})

    api = provider(alias, respond)
    with pytest.raises(ProviderError) as error:
        await api.history()
    assert error.value.kind == Failure.DENIED
    with pytest.raises(ProviderError) as error:
        await api.dispatch(A)
    assert error.value.kind == Failure.UNCERTAIN
    assert len(posts) == 1


@pytest.mark.parametrize("environment", ["public-site", "ru1"])
async def test_ws2_pipeline_identity_and_history(settings, environment):
    from harn.release_versioning import WS2

    settings.bitbucket_api_token = SecretStr("test")
    uid = "{" + str(uuid4()) + "}"
    pattern = "deploy-" + environment
    target = dict(commit=dict(hash=B), selector=dict(type="custom", pattern=pattern),
                  type="pipeline_ref_target", ref_name="master", ref_type="branch")
    other = "ru1" if environment == "public-site" else "public-site"

    def record(name, sha):
        return dict(uuid="id-" + name, environment=dict(name=name),
                    state=dict(name="COMPLETED", status=dict(name="SUCCESSFUL"), completion_date=DATE),
                    release=dict(commit=dict(hash=sha), pipeline=dict(uuid=uid)))

    records = [record(other, A), record("ru2", A), record(environment, B)]

    def respond(req):
        path = req.url.path
        assert path.startswith("/2.0/repositories/davo/ws2")
        if path.endswith("/deployments"):
            return httpx.Response(200, json=dict(values=records))
        if path.endswith("/pipelines"):
            body = json.loads(req.content)["target"]
            assert body["selector"] == target["selector"] and body["commit"]["hash"] == B
            assert body["ref_name"] == "master"
            return httpx.Response(201, json=dict(uuid=uid, build_number=42))
        assert path.endswith("/pipelines/" + uid)
        return httpx.Response(200, json=dict(uuid=uid, repository=dict(full_name=WS2.path),
                                            target=target, build_number=42,
                                            state=dict(name="COMPLETED", result=dict(name="SUCCESSFUL"))))

    api = Deployments(WS2, settings, httpx.MockTransport(respond)).for_environment(environment)
    assert [r.sha for r in await api.history()] == [B]
    run = await api.dispatch(B, branch="master")
    assert await api.evidence(run, B) == ("RELEASED", "id-" + environment)
    records.pop()
    assert await api.evidence(run, B) == (None, None)
    target["selector"]["pattern"] = "deploy-" + other
    with pytest.raises(ProviderError):
        await api.evidence(run, B)
