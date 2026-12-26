import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/deploy.sh"


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    origin = tmp_path / "origin"
    server = tmp_path / "server"
    origin.mkdir()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=origin, text=True).strip()

    git("init", "-q", "-b", "master")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.org")
    (origin / ".gitignore").write_text(".env\n")
    git("add", ".gitignore")
    git("commit", "-qm", "First")
    first = git("rev-parse", "HEAD")
    git("clone", "-q", str(origin), str(server))
    (server / ".env").write_text("PRIVATE=kept")
    git("checkout", "-qb", "develop")
    git("commit", "--allow-empty", "-qm", "Second")
    second = git("rev-parse", "HEAD")
    git("branch", "feature/example")
    git("tag", "-a", "v1.2.0", "-m", "Test")
    git("branch", "conflict")
    git("tag", "conflict", first)
    git("branch", first[:7])
    docker = tmp_path / "docker"
    docker.write_text("""#!/bin/bash
set -eu
test "$HARN_SENTRY_RELEASE" = "$(git rev-parse HEAD)" || exit 1
echo "$COMPOSE_PROJECT_NAME $*" >> "$LOG"
if [[ $1 == volume ]]; then echo harn_harn-data; fi
if [[ $1 == run ]]; then sed "s|/data/|$DB_DIR/|g" | python -; fi
if [[ $* == "$FAIL" ]]; then exit 42; fi
""")
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("FAIL", "")
    monkeypatch.setenv("LOG", str(tmp_path / "log"))
    monkeypatch.setenv("DB_DIR", str(tmp_path))
    return server, first, second


def deploy(server, version, mode="resolve"):
    return subprocess.run(["bash", SCRIPT, mode, server, version], text=True, capture_output=True)


def test_resolve_after_fetch_and_reject_ambiguous_or_dirty(checkout):
    server, first, second = checkout
    for version in ("develop", "feature/example", "v1.2.0", second[:7], second.upper()):
        assert deploy(server, version).stdout.strip() == second
    assert deploy(server, "master").stdout.strip() == first
    for bad in ("conflict", "no-such-branch", "HEAD", "master~1", first[:7], "--help", "x; echo bad"):
        assert deploy(server, bad).returncode != 0
    for name in ("unknown", ".gitignore"):
        (server / name).write_text("dirty")
        assert deploy(server, "develop").returncode != 0
        assert deploy(server, second, "apply").returncode != 0


@pytest.mark.parametrize("fail", ["", "compose build worker", "compose up -d --build --wait --wait-timeout 120 harn model-proxy"])
def test_deploy_backup_and_build_order(checkout, tmp_path, monkeypatch, fail):
    server, first, second = checkout
    assert deploy(server, "develop").returncode == 0
    monkeypatch.setenv("FAIL", fail)
    with sqlite3.connect(tmp_path / "orchestrator.db") as db:
        db.execute("CREATE TABLE data AS SELECT 42 AS value")
    result = deploy(server, second, "apply")
    assert result.returncode == (42 if fail else 0), result.stderr
    assert (server / ".env").read_text() == "PRIVATE=kept"
    assert (server / ".git/HEAD").read_text().strip() == second
    with sqlite3.connect(next(tmp_path.glob("pre-deploy-*.db"))) as copy:
        assert copy.execute("SELECT value FROM data").fetchone() == (42,)
    lines = (tmp_path / "log").read_text().splitlines()
    assert lines[0] == "harn compose config --quiet"
    assert lines[2].startswith("harn run --rm -i --network none -v harn_harn-data:")
    assert lines[3] == "harn compose build worker"
    if fail:
        assert lines[-1] == "harn " + fail
    else:
        assert lines[4:] == ["harn compose up -d --build --wait --wait-timeout 120 harn model-proxy",
                             "harn compose ps", "harn image prune -f"]


@pytest.mark.skipif(not shutil.which("docker"), reason="requires Docker Compose")
def test_compose_rotation_and_worker_tag():
    env = {**os.environ, "HARN_CHAT_ID": "-42", "HARN_ALLOWED_USER_IDS": "[7]", "HARN_BOT_TOKEN": "test",
           "HARN_META_REPO_URL": "test", "OPENAI_API_KEY": "test", "HARN_WORKER_IMAGE": "",
           "HARN_STAGING_SENTRY_DSN": "https://public@example.invalid/1", "HARN_SENTRY_RELEASE": "a" * 40}
    for tag, path in (("", ""), ("example:custom", "/opt/harn/secrets/token")):
        env["HARN_GITHUB_GIT_TOKEN_PATH"] = path
        env["HARN_GITHUB_TOKEN"] = "api-secret"
        env["HARN_WORKER_IMAGE"] = tag
        services = json.loads(subprocess.check_output(
            ["docker", "compose", "--profile", "build-worker", "config", "--format", "json"], cwd=ROOT, env=env
        ))["services"]
        for name in ("harn", "model-proxy"):
            assert services[name]["logging"] == {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}}
            for key in ("HARN_STAGING_SENTRY_DSN", "HARN_SENTRY_RELEASE"):
                assert services[name]["environment"][key] == env[key]
        assert "SENTRY" not in str(services["worker"])
        target = "/run/secrets/github_git_token"
        app = services["harn"]
        assert app["environment"]["HARN_GITHUB_GIT_TOKEN_PATH"] == (target if path else "")
        mount, = (v for v in app["volumes"] if v["target"] == target)
        assert mount["read_only"] and mount["source"] == (path or "/dev/null")
        assert not mount.get("bind", {}).get("create_host_path", False)
        for name in ("worker", "model-proxy"):
            service = services[name]
            assert "api-secret" not in str(service) and target not in str(service)
            assert "HARN_GITHUB" not in str(service)
        assert "logging" not in services["worker"]
        assert services["worker"]["image"] == services["harn"]["environment"]["HARN_WORKER_IMAGE"] == (tag or "harn-drafting:local")


@pytest.mark.skipif(os.getenv("HARN_TEST_DOCKER") != "1", reason="requires Docker daemon")
def test_tagged_worker_survives_prune(tmp_path):
    # Limit the real daemon cleanup to this test's private images.
    key = uuid4().hex
    tag = f"harn-test-{key}:local"
    label = f"harn-test={key}"
    docker = lambda *args: subprocess.check_output(["docker", *args], cwd=tmp_path, text=True).strip()
    try:
        for revision in (1, 2):
            (tmp_path / "Dockerfile").write_text(f"FROM scratch\nLABEL {label} revision={revision}\n")
            docker("build", "-q", "-t", tag, ".")
        image = docker("image", "inspect", "--format", "{{.Id}}", tag)
        docker("image", "prune", "-f", "--filter", f"label={label}")
        assert docker("image", "inspect", "--format", "{{.Id}}", tag) == image
    finally:
        subprocess.run(["docker", "image", "rm", tag], capture_output=True)
