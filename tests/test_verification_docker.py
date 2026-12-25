"""Exercise real, isolated verification containers across scheduler restarts."""

import asyncio
import os
import sqlite3
from time import time

import docker
import pytest

from harn.draft_runs import DraftQueue
from harn.verification import VerificationRuntime, reconcile
from harn.verification_runs import VerificationQueue
from tests.test_implementation import complete, launch, projects, recorded_task, runtime_for
from tests.test_recording import commit


pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(
    os.getenv("HARN_TEST_DOCKER") != "1", reason="requires Docker and worker image")]


async def test_independent_checks(settings, store, tmp_path, open_store, db_path):
    await recorded_task(store, settings, db_path)
    root = await projects(store, settings, tmp_path)
    settings.verification_package_projects = frozenset({'api'})
    script = """
        set -eu
        test "$PWD" = /checkout
        test ! -e dependencies
        test ! -e /source && test ! -e /task && test ! -e /run/secrets/meta_key && test ! -e /run/secrets/github_git_token
        test ! -e /var/run/docker.sock && test ! -e /var/lib/harn/orchestrator.db
        test -z "${HARN_GITHUB_TOKEN+x}${HARN_GITHUB_GIT_TOKEN_PATH+x}"
        test -z "${HARN_BITBUCKET_EMAIL+x}${HARN_BITBUCKET_API_TOKEN+x}"
        test -z "${OPENAI_API_KEY+x}${HARN_BOT_TOKEN+x}${GIT_SSH_COMMAND+x}${HTTPS_PROXY+x}"
        if getent hosts model-proxy; then exit 2; fi
        python -m venv --without-pip dependencies
        echo 'import unittest
class Check(unittest.TestCase):
    def test_file(self):
        self.assertTrue(open("report").read())' >test_report.py
        dependencies/bin/python -m unittest discover
        echo diagnostic >&2
        echo "$(cat report)"
        echo temp >report
        sleep 1
    """
    with sqlite3.connect(db_path) as db:
        for alias, code in (("api", 0), ("ui", 1)):
            db.execute("UPDATE project_bases SET verification_image=?, verification_command=? WHERE alias=?",
                       ("python:3.12-slim", script + f"exit {code}", alias))
    runtime = runtime_for(settings, root)
    queue = DraftQueue(store.engine, settings)
    run = await launch(queue, runtime)
    commit(root / "repos/api", "report", b"new")
    (root / "repos/api/.git/info/exclude").write_text("dependencies\n")
    (root / "repos/api/dependencies").touch()
    await complete(queue, runtime, run, {"changes": "new report", "tests": "passed"})
    client = docker.from_env()
    volumes = set()
    try:
        for alias, expected, code in (("api", "new", 0), ("ui", "original", 1)):
            checks = VerificationQueue(store.engine)
            check = await checks.next_run(int(time()), 90)
            assert check.alias == alias
            adapter = VerificationRuntime(client, settings)
            name = "harn-verify-" + check.run_id
            try:
                for _ in range(100):
                    await reconcile(checks, adapter, check)
                    check = await checks.next_run(int(time()), 90)
                    if check.state != "reserved":
                        break
                    await asyncio.sleep(0.1)
                assert check.state == "launched", (await store.task(-42, 55))
                container = client.containers.get(name)
                assert container.status == "created"
                host = container.attrs["HostConfig"]
                assert not host["AutoRemove"] and host["CapDrop"] == ["ALL"]
                expected_caps = {"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"} if alias == "api" else set()
                assert {cap.removeprefix("CAP_") for cap in host["CapAdd"] or []} == expected_caps
                assert list(container.attrs["NetworkSettings"]["Networks"]) == [name]
                mount, = container.attrs["Mounts"]
                assert mount["Type"] == "volume" and mount["RW"] and mount["Destination"] == "/checkout"
                volumes.add(mount["Name"])
                helper = client.containers.get(name + "-checkout")
                assert helper.attrs["HostConfig"]["NetworkMode"] == "none"
                assert not helper.attrs["HostConfig"]["CapAdd"]
                assert any(m["Destination"] == "/source" and not m["RW"] for m in helper.attrs["Mounts"])
                # Lose the scheduler before start, while running and after exit.
                for phase in ("created", "running", "exited"):
                    await store.engine.dispose()
                    store = await open_store()
                    checks = VerificationQueue(store.engine)
                    assert await checks.next_run(int(time()), 90) == check
                    container.reload()
                    assert container.status == phase
                    await reconcile(checks, VerificationRuntime(client, settings), check)
                    if phase == "running":
                        assert container.wait(timeout=30)["StatusCode"] == code, container.logs()
                assert client.containers.get(name).id == container.id
                await store.engine.dispose()
                store = await open_store()
                checks = VerificationQueue(store.engine)
                terminal = await checks.next_run(int(time()), 90)
                assert terminal.state == ("failed" if code else "passed")
                with sqlite3.connect(db_path) as db:
                    (exit_code, output, cleaned), = db.execute(
                        "SELECT exit_code, log, cleaned FROM verification_runs WHERE alias=?", (alias,))
                    assert (exit_code, cleaned) == (code, 0)
                    assert expected in output and "diagnostic" in output
                await reconcile(checks, adapter, terminal)
                with pytest.raises(docker.errors.NotFound):
                    client.containers.get(name)
                with pytest.raises(docker.errors.NotFound):
                    client.volumes.get(name)
                assert (root / "repos" / alias / "report").read_text() == expected
            finally:
                adapter.cleanup(check)
        assert len(volumes) == 2
    finally:
        client.close()


async def test_lost_after_launch_intent(settings, store, tmp_path, db_path, open_store):
    from tests.test_verification import handoff
    await handoff(settings, store, tmp_path)
    with sqlite3.connect(db_path) as db:
        for table in ("verification_projects", "project_bases"):
            db.execute(f"UPDATE {table} SET verification_image='python:3.12-slim'")
    queue = VerificationQueue(store.engine)
    check = await queue.next_run(int(time()), 90)
    client = docker.from_env()
    runtime = VerificationRuntime(client, settings)
    try:
        for _ in range(100):
            if runtime.prepare(check):
                break
            await asyncio.sleep(0.1)
        container = runtime.resource(client.containers, check)
        assert container.status == "created"
        store = await open_store()
        queue = VerificationQueue(store.engine)
        assert await queue.next_run(int(time()), 90) == check
        await reconcile(queue, runtime, check)
        assert runtime.resource(client.containers, check).id == container.id
        container.remove()
        await reconcile(queue, runtime, await queue.next_run(int(time()), 90))
        failed = await queue.next_run(int(time()), 90)
        assert failed.state == "failed"
        assert runtime.resource(client.volumes, check)
        runtime.cleanup(failed)
        await reconcile(queue, runtime, failed)
        assert await queue.next_run(int(time()), 90) is None
        with sqlite3.connect(db_path) as db:
            assert db.execute("SELECT failure_kind, cleaned FROM verification_runs").fetchall() == [
                ("infrastructure", 1)]
    finally:
        runtime.cleanup(check)
        client.close()


@pytest.mark.skipif(os.getenv("HARN_TEST_IMAGE_CACHE") != "1", reason="requires disposable Docker image cache")
async def test_profile_across_implementations(settings, store, tmp_path, db_path, open_store):
    """Reconcile real checkout archives across source-only and dependency changes."""
    import json
    from uuid import uuid4

    from tests.test_verification import retry

    base = "python:3.12-bookworm@sha256:d1f53c761efb83cc3c238a8ee02e85384c7482f2b282fcbc817e5a38e3d55cd7"
    settings.worker_image = base
    settings.verification_package_projects = frozenset({"api"})
    await recorded_task(store, settings, db_path)
    root = await projects(store, settings, tmp_path)
    recipe = f"FROM {base}\nLABEL test={uuid4().hex}\nCOPY pyproject.toml uv.lock .python-version /inputs/\n"
    profile = json.dumps(dict(image="build://demo", revision="a"*40, recipes=[recipe],
                              manifest='inputs=["pyproject.toml","uv.lock",".python-version"]'))
    with sqlite3.connect(db_path) as db:
        db.execute("INSERT INTO verification_profiles VALUES (3,'api',?)", (profile,))
        db.execute("""UPDATE project_bases SET verification_image='build://demo',
            verification_command='test ! -f marker && touch marker && cmp uv.lock /inputs/uv.lock && grep repaired report'
            WHERE alias='api'""")
    client = docker.from_env()
    runtime = VerificationRuntime(client, settings)
    built = set()
    try:
        for attempt, report in enumerate((b"first", b"second", b"repaired")):
            drafts = DraftQueue(store.engine, settings)
            worker = runtime_for(settings, root)
            run = await launch(drafts, worker)
            repo = root / "repos/api"
            if attempt == 0:
                commit(repo, ".python-version", b"3.12")
                commit(repo, "pyproject.toml", b'[project]\nname="api"\nversion="1"\ndependencies=["demo"]')
                commit(repo, "Dockerfile", b"FROM scratch\nRUN false")
            if attempt != 1:
                lock = ('version=1\n[[package]]\nname="api"\nversion="1"\nsource={virtual="."}\n'
                        f'[[package]]\nname="demo"\nversion="{attempt+1}"\nsource={{registry="https://example.org"}}')
                commit(repo, "uv.lock", lock.encode())
            commit(repo, "report", report)
            await complete(drafts, worker, run, {"changes": "report", "tests": "checked"})
            queue = VerificationQueue(store.engine)
            check = await queue.next_run(int(time()), 120)
            try:
                for _ in range(100):
                    await reconcile(queue, runtime, check)
                    check = await queue.next_run(int(time()), 120)
                    if check.state != "reserved":
                        break
                    await asyncio.sleep(0.1)
                assert check.state == "launched", (await store.task(-42, 55)).failure
                container = runtime.resource(client.containers, check)
                image_id = container.attrs["Image"]
                reused = image_id in built
                built.add(image_id)
                assert not container.attrs["HostConfig"]["CapAdd"]
                store = await open_store()
                queue = VerificationQueue(store.engine)
                await reconcile(queue, runtime, check)
                container.wait(timeout=20)
                await reconcile(queue, runtime, check)
                terminal = await queue.next_run(int(time()), 120)
                assert terminal.state == ("passed" if attempt == 2 else "failed")
                with sqlite3.connect(db_path) as db:
                    current, cache, duration = db.execute("""
                        SELECT image_id,cache,ready-started FROM verification_environments WHERE run_id=?
                    """, (check.run_id,)).fetchone()
                assert current == image_id
                if attempt == 1:
                    assert reused and cache == "HIT" and duration < 5
                else:
                    assert not reused and cache == "MISS"
                await reconcile(queue, runtime, terminal)
            finally:
                runtime.cleanup(check)
            if attempt < 2:
                await retry(store, settings, 310 + 2 * attempt)
    finally:
        for image_id in built:
            client.images.remove(image_id)
        client.close()
