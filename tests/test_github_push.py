"""Exercise Git's HTTPS client and credential protocol without contacting GitHub."""

import base64
import os
import shutil
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

import pytest
from pydantic import ValidationError

from harn import git_transport, github_credential
from harn.config import Settings, settings_error_message
from harn.git_transport import WorkspaceError, push_verified
from harn.git_urls import Repository
from tests.test_publication import Remotes, verified
from tests.test_publication_git import LocalInspection
from tests.test_recording import TOPIC, commit, git
from tests.test_verification import retry


TOKEN = "github_pat_fakeGitSecret"
API = "github_pat_fakeApiSecret"
REPO = Repository.parse("https://GitHub.com/Example/API.git/")
REF = "refs/heads/ai/task-8"


def test_token_settings(monkeypatch, tmp_path):
    def load(path):
        monkeypatch.setenv("HARN_GITHUB_GIT_TOKEN_PATH", path)
        return Settings(_env_file=None, bot_token="test", chat_id=-42, allowed_user_ids=[1],
                        meta_repo_url="https://github.com/team/meta")

    assert load("").github_git_token_path is None
    assert load(str(tmp_path)).github_git_token_path == tmp_path
    with pytest.raises(ValidationError) as error:
        load("relative")
    assert "absolute path" in settings_error_message(error.value)


@pytest.mark.parametrize("operation, url", [
    ("get", "http://github.com/example/api.git"),
    ("get", "https://github.com.invalid/example/api.git"),
    ("get", "https://github.com:8443/example/api.git"),
    ("get", "https://github.com/example/other.git"),
    ("get", "https://github.com/example/api.git/extra"),
    ("get", "https://github.com"),
    ("store", "https://github.com/example/api.git"),
    ("erase", "https://github.com/example/api.git"),
])
def test_helper_refuses_unrelated_requests(tmp_path, operation, url):
    secret = tmp_path / "pat"
    secret.write_text(TOKEN)
    parsed = urlsplit(url)
    request = f"protocol={parsed.scheme}\nhost={parsed.netloc}\npath={parsed.path.lstrip('/')}\n\n"
    result = subprocess.run([sys.executable, "-I", github_credential.__file__, secret, "example/api.git", operation],
                            input=request, text=True, capture_output=True, check=True)
    assert not result.stdout and not result.stderr and secret.read_text() == TOKEN


@pytest.fixture
def github(tmp_path, monkeypatch):
    if not shutil.which("openssl"):
        pytest.skip("requires openssl to issue a local test certificate")
    remote = tmp_path / "example/api.git"
    remote.mkdir(parents=True)
    git(remote, "init", "--bare")
    cert, key = tmp_path / "cert", tmp_path / "key"
    subprocess.run(["openssl", "req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                    "-subj", "/CN=github.com", "-addext", "subjectAltName=DNS:github.com",
                    "-keyout", key, "-out", cert], capture_output=True, check=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    expected = "Basic " + base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_CONNECT(self):
            # Terminate the test tunnel locally so Git sees the exact production hostname.
            assert self.path == "github.com:443"
            self.send_response_only(200)
            self.end_headers()
            with context.wrap_socket(self.connection, server_side=True) as tls:
                Handler(tls, self.client_address, self.server)

        def do_GET(self):
            url = urlsplit(self.path)
            auth = self.headers.get("Authorization")
            requests.append((url.path, auth == expected))
            if auth != expected:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="GitHub"')
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.server.status != 200:
                self.send_response(self.server.status)
                self.send_header("Location", "https://github.com/other/api.git/info/refs")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                response = subprocess.check_output(["git", "http-backend"], input=body, env={
                    "PATH": os.defpath, "GIT_PROJECT_ROOT": str(tmp_path), "GIT_HTTP_EXPORT_ALL": "1",
                    "PATH_INFO": url.path, "QUERY_STRING": url.query, "REQUEST_METHOD": self.command,
                    "CONTENT_TYPE": self.headers.get("Content-Type", ""), "REMOTE_USER": "tester",
                })
                self.send_response_only(200)
                self.send_header("Content-Length", str(len(response.split(b"\r\n\r\n", 1)[1])))
                self.flush_headers()
                self.wfile.write(response)

        do_POST = do_GET

    original = git_transport._run_git

    def local_push(*args, cwd=None, env=None):
        if "ls-remote" in args:
            assert args[-2] == "https://github.com/example/api"
            return original(*args[:-2], str(remote), args[-1], cwd=cwd)
        assert git(cwd, "rev-parse", "--is-bare-repository").strip() == b"true"
        assert args[-2] == "https://github.com/example/api.git"
        assert not any(secret in repr((args, env)) for secret in (TOKEN, API))
        assert "GIT_CONFIG_COUNT" not in env and "GIT_TRACE_CURL" not in env
        return original(*args, cwd=cwd, env={**env, "GIT_SSL_CAINFO": str(cert),
                                            "https_proxy": f"http://127.0.0.1:{server.server_port}"})

    monkeypatch.setenv("HARN_GITHUB_TOKEN", API)
    monkeypatch.setenv("GIT_TRACE_CURL", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.helper")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"!touch {tmp_path}/leak")
    monkeypatch.setattr(git_transport, "_run_git", local_push)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.status = 200
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield remote, server, requests
        finally:
            server.shutdown()
            thread.join()
            assert not (tmp_path / "leak").exists()


@pytest.mark.parametrize("case, message", [
    ("ok", ""), ("missing", "token file"), ("malformed", "token file"),
    ("invalid", "authentication failed"), ("forbidden", "write permissions"),
    ("redirect", "push failed"), ("rejected", "push rejected"),
])
def test_github_https_push(tmp_path, github, case, message, caplog, capsys):
    remote, server, requests = github
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init")
    commit(source, "report", b"verified")
    sha = git(source, "rev-parse", "HEAD").decode().strip()
    bare = tmp_path / "trusted"
    git(source, "clone", "--bare", ".", str(bare))
    secret = tmp_path / "Git token's file"
    if case != "missing":
        secret.write_text({"invalid": "expired", "malformed": "first\nsecond"}.get(case, TOKEN) + "\n")
    server.status = {"forbidden": 403, "redirect": 302}.get(case, 200)
    if case == "rejected":
        hook = remote / "hooks/pre-receive"
        hook.write_text(f"#!/bin/sh\necho {TOKEN} >&2\nexit 1\n")
        hook.chmod(0o755)
    if message:
        with pytest.raises(WorkspaceError, match=message) as error:
            push_verified(bare, REPO, f"{sha}:{REF}", secret)
        assert TOKEN not in str(error.value) and API not in str(error.value)
        assert not git(remote, "branch")
    else:
        push_verified(bare, REPO, f"{sha}:{REF}", secret, dry_run=True)
        assert not git(remote, "branch")
        push_verified(bare, REPO, f"{sha}:{REF}", secret)
        assert git(remote, "show-ref").decode().strip() == f"{sha} {REF}"
        git(source, "switch", "--orphan", "rebased")
        commit(source, "report", b"verified rewrite")
        candidate = git(source, "rev-parse", "HEAD").decode().strip()
        git(bare, "fetch", str(source), candidate)
        push_verified(bare, REPO, f"{candidate}:{REF}", secret, lease=(8, sha))
        assert git(remote, "show-ref").decode().strip() == f"{candidate} {REF}"
        assert ("/example/api.git/git-receive-pack", True) in requests
    assert requests and all(path.startswith("/example/api.git/") for path, _ in requests)
    output = caplog.text + str(capsys.readouterr())
    assert TOKEN not in output and API not in output


@pytest.mark.parametrize("url, configured", [
    ("https://github.com/example/api", False),
    ("git@github.com:example/api.git", True),
    ("https://bitbucket.org/example/api", True),
])
def test_other_transports_keep_service_config(monkeypatch, tmp_path, url, configured):
    repo = Repository.parse(url)
    monkeypatch.setenv("HARN_GITHUB_TOKEN", API)
    monkeypatch.setenv("GIT_SSH_COMMAND", "custom-ssh")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/external/helpers")

    def capture(*args, cwd, env):
        assert args[-2] == repo.remote
        assert env["GIT_SSH_COMMAND"] == "custom-ssh"
        assert env["GIT_CONFIG_GLOBAL"] == "/external/helpers"
        assert "credential.helper" not in str(args)
        assert API not in repr((args, env))

    monkeypatch.setattr(git_transport, "_run_git", capture)
    push_verified(tmp_path, repo, f"HEAD:{REF}", tmp_path / "missing" if configured else None)


@pytest.mark.asyncio
async def test_retry_after_denied_github_push(tmp_path, github, store, settings, caplog):
    remote, server, requests = github
    root = await verified(settings, store, tmp_path, ("api",))
    sha = git(root / "repos/api", "rev-parse", "HEAD").decode().strip()
    settings.github_git_token_path = tmp_path / "secret"
    settings.github_git_token_path.write_text(TOKEN)
    publisher = LocalInspection(settings)
    provider = Remotes()
    provider.tips[REPO] = sha

    server.status = 403
    await provider.run(store, publisher)
    task = await store.task(-42, TOPIC)
    assert task.state == "FAILED" and "write permissions" in task.failure.reason
    assert not git(remote, "branch") and not provider.posts
    assert TOKEN not in task.failure.reason and API not in task.failure.reason

    server.status = 200
    await retry(store, settings)
    await provider.run(store, publisher)
    assert not await provider.run(store, publisher)
    assert (await store.task(-42, TOPIC)).state == "IMPLEMENTED"
    assert provider.posts == [REPO]
    assert requests.count(("/example/api.git/git-receive-pack", True)) == 1
    assert git(remote, "show-ref").decode().strip() == f"{sha} refs/heads/ai/task-3"
    assert TOKEN not in caplog.text and API not in caplog.text
