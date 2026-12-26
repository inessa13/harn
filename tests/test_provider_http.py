import base64
import logging

import httpx
import pytest

from harn.config import Settings
from harn.git_transport import git_environment
from harn.git_urls import Host
from harn.provider_http import Failure, ProviderError, api_client, request


pytestmark = pytest.mark.asyncio
SECRETS = {
    "HARN_GITHUB_TOKEN": "gh-private",
    "HARN_BITBUCKET_EMAIL": "private@example.org",
    "HARN_BITBUCKET_API_TOKEN": "bb-private",
}


@pytest.mark.parametrize("github,bitbucket", [(False, False), (True, False), (False, True), (True, True)])
async def test_independent_credentials(monkeypatch, github, bitbucket, caplog, tmp_path):
    git_token = tmp_path / "token"
    git_token.write_text("github_pat_private")
    monkeypatch.setenv("HARN_GITHUB_GIT_TOKEN_PATH", str(git_token))
    assert "HARN_GITHUB_GIT_TOKEN_PATH" not in git_environment()
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value if (github if "GITHUB" in name else bitbucket) else "")
    settings = Settings(_env_file=None, bot_token="test", chat_id=-42, allowed_user_ids=[1],
                        meta_repo_url="https://github.com/team/meta")
    assert not set(SECRETS).intersection(git_environment())
    caplog.set_level(logging.DEBUG)
    requests = []

    def respond(req):
        requests.append((req.url.host, req.headers["Authorization"]))
        assert all(0 < n <= 30 for n in req.extensions["timeout"].values())
        return httpx.Response(200, json=[])

    for host, enabled in [(Host.GITHUB, github), (Host.BITBUCKET, bitbucket)]:
        if not enabled:
            with pytest.raises(ProviderError) as error:
                api_client(host, "lookup", settings)
            assert error.value.kind == Failure.CREDENTIALS
            continue
        async with api_client(host, "lookup", settings, httpx.MockTransport(respond)) as client:
            await request(client, host, "lookup", "/repos")
    expected = []
    if github:
        expected.append(("api.github.com", "Bearer gh-private"))
    basic = base64.b64encode(b"private@example.org:bb-private").decode()
    if bitbucket:
        expected.append(("api.bitbucket.org", "Bearer bb-private"))
    assert requests == expected
    for secret in [*SECRETS.values(), basic]:
        assert secret not in caplog.text + repr(settings)


@pytest.mark.parametrize("host", list(Host))
@pytest.mark.parametrize("status,kind", [
    (301, Failure.MALFORMED), (401, Failure.DENIED), (403, Failure.DENIED),
    (404, Failure.DENIED), (429, Failure.THROTTLED), (503, Failure.TRANSPORT),
    (None, Failure.TRANSPORT),
])
async def test_safe_failures(host, status, kind, settings, caplog):
    settings = Settings(_env_file=None, **{**settings.model_dump(), **{
        k.removeprefix("HARN_").lower(): v for k, v in SECRETS.items()
    }})
    calls = []
    caplog.set_level(logging.DEBUG)

    def respond(req):
        calls.append(req.url.host)
        if status is None:
            raise httpx.ReadTimeout("raw-private")
        headers = {"Location": "https://elsewhere.invalid/raw-private"}
        if status == 429:
            headers["Retry-After"] = "17"
        return httpx.Response(status, text="raw-private", headers=headers)

    async with api_client(host, "lookup", settings, httpx.MockTransport(respond)) as client:
        with pytest.raises(ProviderError) as error:
            await request(client, host, "lookup", "/repos")
    assert calls == [f"api.{host}"]
    assert error.value.host == host and error.value.operation == "lookup"
    assert error.value.kind == kind and error.value.status == status
    assert error.value.retry_after == (17 if status == 429 else None)
    for secret in [*SECRETS.values(), "raw-private"]:
        assert secret not in caplog.text + str(error.value) + repr(error.value)


@pytest.mark.parametrize("link", [
    "https://outside.example/pulls?page=2", "http://api.github.com/pulls?page=2",
    "https://api.github.com@outside.example/pulls?page=2", "https://api.github.com/pulls?page=1",
    "https://api.github.com/pulls?page=2&access_token=secret", "https://api.github.com/pulls?page=3",
    "https://api.github.com/other?page=2", "https://api.github.com:8080/pulls?page=2",
])
async def test_untrusted_page(link):
    from harn.provider_http import next_page

    response = httpx.Response(200, request=httpx.Request("GET", "https://api.github.com/pulls"))
    with pytest.raises(ValueError):
        next_page(response, link)
