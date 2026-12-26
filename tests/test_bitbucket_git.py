"""Exercise Bitbucket Git against a local TLS endpoint with disposable credentials."""

import shlex
import subprocess
from pathlib import Path

import pytest
from pydantic import SecretStr

from harn import git_transport
from harn.git_providers import provider_for
from harn.git_transport import WorkspaceError, git_access
from harn.git_urls import Repository
from tests.https_git import bitbucket_endpoint
from tests.test_recording import commit, git

TOKEN = "AT_test+/=.-_123"
REPO = Repository.parse("git@ssh.bitbucket.org:example/ui.git")
URL = "https://bitbucket.org/example/ui.git"


@pytest.fixture
def bitbucket(tmp_path, settings, monkeypatch):
    remote = tmp_path / "example/ui.git"
    remote.mkdir(parents=True)
    git(remote, "init", "--bare", "-b", "master")
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-b", "master")
    commit(source, "projects.toml", b'[projects.ui]\nurl="git@bitbucket.org:example/ui.git"')
    git(source, "push", str(remote), "master")
    settings.bitbucket_api_token = SecretStr(TOKEN)
    with bitbucket_endpoint(tmp_path, monkeypatch, TOKEN) as (server, requests):
        yield remote, server, requests


def test_credential_scope_and_lifetime(settings, monkeypatch):
    settings.bitbucket_api_token = SecretStr(TOKEN)
    for key in ("HARN_BITBUCKET_API_TOKEN", "GIT_TRACE_CURL", "GIT_CONFIG_COUNT", "GIT_ASKPASS", "GIT_SSH_COMMAND"):
        monkeypatch.setenv(key, TOKEN)
    with git_access(REPO, settings) as access:
        assert access.url == URL and TOKEN not in repr(access)
        helper, = [item.split("!", 1)[1] for item in access.options if item.startswith("credential.helper=!")]
        argv = shlex.split(helper)
        path = Path(argv[-3])
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.read_text() == TOKEN
        for action, protocol, host, name in [
            ("get", "http", "bitbucket.org", "example/ui.git"),
            ("get", "https", "github.com", "example/ui.git"),
            ("get", "https", "bitbucket.org:443", "example/ui.git"),
            ("get", "https", "bitbucket.org", "example/ui.git/extra"),
            ("get", "https", "bitbucket.org", "example/other.git"),
            ("store", "https", "bitbucket.org", "example/ui.git"),
            ("erase", "https", "bitbucket.org", "example/ui.git"),
        ]:
            result = subprocess.run([*argv, action], text=True, capture_output=True, check=True,
                                    input=f"protocol={protocol}\nhost={host}\npath={name}\n\n")
            assert not result.stdout and not result.stderr
    assert not path.exists()


@pytest.mark.parametrize("url", [URL, "git@bitbucket.org:example/ui.git", REPO.url, "ssh://git@bitbucket.org/example/ui.git"])
def test_https_lookup(settings, bitbucket, monkeypatch, url):
    remote, _, requests = bitbucket
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "url.ssh://elsewhere/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", URL)
    branch = provider_for(Repository.parse(url), settings).resolve_branch()
    assert branch == ("master", git(remote, "rev-parse", "HEAD").decode().strip())
    assert ("/example/ui.git/info/refs", True) in requests


@pytest.mark.parametrize("status,reason", [(401, "authentication failed"), (403, "access permissions"),
                                           (302, "could not be determined")])
def test_rejection(settings, bitbucket, status, reason, caplog, monkeypatch):
    _, server, requests = bitbucket
    server.status = status
    run = git_transport._run_git
    paths = []

    def capture(*args, cwd, env):
        assert TOKEN not in repr((args, env))
        assert URL in args
        helper, = [item for item in args if item.startswith("credential.helper=!")]
        paths.append(Path(shlex.split(helper)[-3]))
        return run(*args, cwd=cwd, env=env)

    monkeypatch.setattr(git_transport, "_run_git", capture)
    with pytest.raises(WorkspaceError, match=reason) as error:
        provider_for(REPO, settings).resolve_branch()
    assert len(paths) == 1 and not paths[0].exists()
    assert requests and URL in str(error.value) and TOKEN not in str(error.value) + caplog.text


def test_catalog_clone_publication_rebase_and_cleanup(tmp_path, settings, bitbucket):
    from types import SimpleNamespace

    from harn import rebase_git
    from harn.catalog import load_catalog
    from harn.git_transport import PushRejected, push_verified
    from harn.publication import Batch, Project
    from harn.release_versioning import tag_target
    from harn.storage import ProjectBase
    from harn.workspace import prepare_checkout, task_directory
    from tests.test_publication_git import LocalInspection

    remote, server, requests = bitbucket
    settings.meta_repo_url = REPO.url
    settings.workspace_root = tmp_path / "tasks"
    catalog = load_catalog(settings, fresh=True)
    assert catalog["ui"]["url"] == "git@bitbucket.org:example/ui.git"
    server.status = 401
    assert load_catalog(settings) == catalog
    server.status = 200
    settings.meta_repo_url = URL
    assert load_catalog(settings, fresh=True) == catalog
    provider = provider_for(REPO, settings)
    with pytest.raises(WorkspaceError, match="does not exist"):
        provider.resolve_branch("missing")
    base = provider.resolve_branch().sha
    git(remote, "tag", "v1", base)
    assert tag_target(REPO, "v1", settings) == base
    assert tag_target(REPO, "v2", settings) is None
    root = task_directory(settings.workspace_root, 3)
    saved = ProjectBase(URL, "master", base, "python", "true")
    prepare_checkout(root, "ui", saved, "ai/task-3", settings)
    checkout = root / "repos/ui"
    assert git(checkout, "remote", "get-url", "origin").decode().strip() == URL
    config = (checkout / ".git/config").read_text()
    assert TOKEN not in config and "credential" not in config and "harn-git-" not in config
    git(checkout, "remote", "set-url", "origin", REPO.url)
    prepare_checkout(root, "ui", saved, "ai/task-3", settings)
    commit(checkout, "task.txt", b"verified")
    head = git(checkout, "rev-parse", "HEAD").decode().strip()
    project = Project("ui", Repository.parse(URL), "master", base, head)
    batch = Batch(3, "batch", 1, "approval", (project,))
    publish = LocalInspection(settings)
    publish.preflight(batch)
    publish.push(batch, project)
    assert publish.tip(batch, project) == head

    source = tmp_path / "source"
    commit(source, "upstream", b"master")
    git(source, "push", str(remote), "master")
    row = SimpleNamespace(master=provider.resolve_branch().sha, task_id=3, head=head, token="1" * 32)
    row.candidate, conflict = rebase_git.replay(settings.workspace_root, row, REPO, [], settings=settings)
    assert not conflict and row.candidate != head
    bare = tmp_path / "bare"
    rebase_git.export(settings.workspace_root, row, bare)
    ref = "refs/heads/ai/task-3"
    push_verified(bare, REPO, f"{row.candidate}:{ref}", settings, lease=(3, head))
    assert publish.tip(batch, project) == row.candidate
    with pytest.raises(PushRejected):
        push_verified(bare, REPO, ":" + ref, settings, lease=(3, head), delete=True)
    assert publish.tip(batch, project) == row.candidate
    push_verified(bare, REPO, ":" + ref, settings, lease=(3, row.candidate), delete=True)
    assert publish.tip(batch, project) is None
    assert ("/example/ui.git/git-receive-pack", True) in requests


def test_network_error_omits_remote_output(settings, monkeypatch):
    settings.bitbucket_api_token = SecretStr(TOKEN)

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(128, args, stderr=f"Could not resolve host {TOKEN}".encode())

    monkeypatch.setattr(git_transport, "_run_git", fail)
    with pytest.raises(WorkspaceError, match="Network") as failure:
        provider_for(REPO, settings).resolve_branch()
    assert TOKEN not in str(failure.value)


def test_compose_keeps_bitbucket_token_in_orchestrator():
    import yaml

    services = yaml.safe_load(Path("compose.yaml").read_text())["services"]
    assert "HARN_BITBUCKET_API_TOKEN" in services["harn"]["environment"]
    for name in ("worker", "model-proxy"):
        assert "HARN_BITBUCKET_API_TOKEN" not in str(services[name])


def test_worker_and_verification_exclude_credentials(settings, tmp_path, monkeypatch):
    from unittest.mock import Mock

    from harn import canonical
    from harn.draft_runs import Run
    from harn.drafting import RuntimeRunner
    from harn.verification import VerificationRuntime
    from harn.verification_runs import Check
    from harn.workspace import ensure_scaffold, task_directory

    monkeypatch.setenv("HARN_BITBUCKET_API_TOKEN", TOKEN)
    settings.bitbucket_api_token = SecretStr(TOKEN)
    settings.workspace_root = tmp_path / "tasks"
    root = task_directory(settings.workspace_root, 1)
    ensure_scaffold(root, 1)
    (root / "repos/ui").mkdir()
    run = Run("draft", 1, "test", None, "queued", 0, ["ui"], None, "model")
    canonical.folder(settings.workspace_root, run).mkdir(parents=True)
    client = Mock()
    check = Check("verify", "draft", 1, "ui", "a" * 40, "python", "true", "queued", 0)
    verify = VerificationRuntime(client, settings)
    verify.resource = Mock(return_value=Mock(name="volume"))
    with git_access(REPO, settings) as access:
        RuntimeRunner(client, settings).create(run)
        verify.create(check, helper=True)
        verify.create(check)
        calls = client.containers.create.call_args_list
        assert len(calls) == 3 and access.options
        helper, = [item for item in access.options if item.startswith("credential.helper=!")]
        secret_path = shlex.split(helper)[-3]
        for call in calls:
            assert all(value not in repr(call) for value in (TOKEN, "HARN_BITBUCKET_API_TOKEN", secret_path))


@pytest.mark.asyncio
async def test_authenticated_recording_and_parent_guard(settings, bitbucket, tmp_path, store, db_path):
    from harn.canonical import fetch
    from harn.recording import RecordingError, RecordingRepository, record_one
    from harn.spec_recordings import RecordingQueue
    from tests.test_recording import FILES, approve, assert_tree, recordings

    remote, _, _ = bitbucket
    settings.meta_repo_url = REPO.url
    original = (await fetch(URL, "", settings)).sha
    await approve(store, db_path, settings)
    assert await record_one(settings, RecordingQueue(store.engine))
    _, branch, parent, candidate, sha, link = recordings(db_path)[0]
    assert (branch, parent, candidate, link) == ("master", original, sha, "https://bitbucket.org/example/ui/commits/" + sha)
    assert_tree(remote, sha, FILES)
    assert TOKEN.encode() not in db_path.read_bytes()
    root = tmp_path / "record"
    root.mkdir()
    repo = RecordingRepository(root, 3, URL, FILES, settings)
    await repo.initialize()
    ref = "refs/heads/master"
    assert await repo.fetch(ref) == sha
    # This would be a valid fast-forward even after the remote was rewound.
    new = await repo.path_commit(sha, "1700000000", "Test parent guard")
    git(remote, "update-ref", ref, original, sha)
    with pytest.raises(RecordingError, match="Could not push"):
        await repo.push(ref, sha, new)
    assert await repo.fetch(ref) == original


@pytest.mark.asyncio
async def test_recording_cancellation_disposes_token(settings, tmp_path, monkeypatch):
    import asyncio

    from harn.recording import RecordingRepository

    settings.bitbucket_api_token = SecretStr(TOKEN)
    repo = RecordingRepository(tmp_path, 3, URL, {}, settings)
    started = asyncio.Event()
    paths = []
    spawn = asyncio.create_subprocess_exec

    async def delayed(*args, **kwargs):
        helper, = [item for item in args if item.startswith("credential.helper=!")]
        paths.append(Path(shlex.split(helper)[-3]))
        assert TOKEN not in repr((args, kwargs))
        process = await spawn("sleep", "60", **kwargs)
        started.set()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed)
    task = asyncio.create_task(repo.default_branch())
    await asyncio.wait_for(started.wait(), timeout=5)
    assert paths[0].exists()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not paths[0].exists()
