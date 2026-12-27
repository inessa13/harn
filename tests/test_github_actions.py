from dataclasses import replace

import httpx
import pytest
from pydantic import SecretStr

from harn import github_actions as actions
from harn.git_providers import provider_for
from harn.git_urls import Repository
from harn.interfaces import Failure, Inspection, ProviderError, PullRequest, PullState

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("logs", ["expired", "available", "foreign"])
async def test_actions(settings, logs):
    repo = Repository.parse("https://github.com/inessa13/davo-tools")
    head, master = "a" * 40, "b" * 40
    pr = PullRequest(repo, "ai/task-29", "master", 14, repo.url + "/pull/14", PullState.OPEN, head, "")
    live = Inspection(pr, master, None, False, master)
    association = dict(number=14, head=dict(ref=pr.source, sha=head), base=dict(ref="master", sha=master))
    run = dict(event="pull_request", id=42, workflow_id=3, run_attempt=2, status="completed", conclusion="failure",
               head_sha=head, head_branch=pr.source, pull_requests=[association])
    writes = []

    def remote(req):
        if req.url.host == "logs.blob.core.windows.net":
            assert "authorization" not in req.headers
            return httpx.Response(200, text="secret=abcd\nE AssertionError: assert '[repo-4]' not in 'private'\n"
                                 "FAILED test.py::test_cancel[cit] - abc\n==== 1 failed, 1013 passed in 12s ====\n"
                                 "FAILED ghp_supersecret\n" + "noise" * 200)
        assert req.url.host == "api.github.com"
        assert req.headers["authorization"] == "Bearer secret"
        path = req.url.path
        if path.endswith("/actions/runs"):
            assert req.url.params["head_sha"] == head
            return httpx.Response(200, json={"workflow_runs": [
                dict(run, id=43, pull_requests=[dict(association, number=15)]),
                dict(run, id=44, pull_requests=[dict(association, base=dict(ref="master", sha=head))]),
                dict(run, id=45, head_branch="fork"), run, dict(run, id=41, conclusion="success")]})
        if path.endswith("/42/attempts/2/jobs"):
            job = dict(id=7, name="Python 3.12", run_id=42, run_attempt=2, head_sha=head,
                       status="completed", conclusion="failure")
            return httpx.Response(200, json={"jobs": [dict(job, run_attempt=1), job]})
        if path.endswith("/jobs/7/logs"):
            if logs == "expired":
                return httpx.Response(410)
            host = "evil.invalid" if logs == "foreign" else "logs.blob.core.windows.net"
            return httpx.Response(302, headers={"location": f"https://{host}/log?sig=private"})
        assert path.endswith("/42/rerun-failed-jobs") and req.method == "POST"
        writes.append(req)
        raise httpx.ReadTimeout("uncertain")

    settings.github_token = SecretStr("secret")
    api = provider_for(repo, settings, transport=httpx.MockTransport(remote))
    runs = await actions.current(api, live)
    assert runs == {3: actions.Run(3, 42, 2, "failure")}
    with pytest.raises(actions.Failed) as error:
        await actions.evaluate(api, live, runs)
    job, = error.value.evidence["jobs"]
    assert job["name"] == "Python 3.12"
    assert "private" not in str(job) and "secret" not in str(job)
    if logs == "available":
        assert "test_cancel" in job["excerpt"] and "1013 passed" in job["excerpt"] and "[repo-4]" in job["excerpt"]
    else:
        assert not job["excerpt"]
    assert not await actions.evaluate(api, live, {3: replace(runs[3], conclusion=None)})
    with pytest.raises(ProviderError) as exc:
        await actions.retry(api, runs[3])
    assert exc.value.kind == Failure.UNCERTAIN and len(writes) == 1
