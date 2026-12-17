"""Run with HARN_TEST_DOCKER=1 after building the worker and orchestrator."""

import asyncio
import json
import os
import sqlite3
import subprocess
from contextlib import ExitStack
from pathlib import Path
from time import time
from uuid import uuid4

import docker
import pytest

from harn.draft_runs import DraftQueue
from harn.drafting import RuntimeRunner, process_run, worker_mounts
from harn.telegram import deliver_one, handle_update
from harn.workspace import ensure_scaffold, task_directory
from tests.fixtures import event, write_change


@pytest.mark.skipif(os.getenv("HARN_TEST_DOCKER") != "1", reason="requires built worker and proxy images")
@pytest.mark.asyncio
async def test_worker_and_codex_resume(settings, store, open_store, db_path, tmp_path, catalog, bot):
    settings.workspace_root = tmp_path / "workspaces"
    root = task_directory(settings.workspace_root, 1)
    ensure_scaffold(root, 1)
    write_change(root, 1)
    for alias in ("api", "ui"):
        checkout = root / "repos" / alias
        subprocess.run(["git", "init", "--quiet", checkout], check=True)
        (checkout / "README").write_text(alias)
        subprocess.run(["git", "add", "README"], cwd=checkout, check=True)
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
                        "commit", "--quiet", "-m", "Base"], cwd=checkout, check=True)
    await handle_update(event(1, "repos: api, ui\nRead two projects"), settings, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    queue = DraftQueue(store.engine)
    run = await queue.next_run(int(time()), 120)
    client = docker.from_env()
    with ExitStack() as stack:
        stack.callback(client.close)
        net = client.networks.create("harn-test-" + uuid4().hex, internal=True)
        stack.callback(net.remove)
        settings.worker_network = net.name
        app_image = os.getenv("HARN_TEST_PROXY_IMAGE", "harn-orchestrator:test")
        fixture = Path(__file__).with_name("draft_upstream.py").read_text()

        def service(alias, command, environment):
            container = client.containers.create(
                app_image, command, environment=environment, network=net.name,
                networking_config={net.name: client.api.create_endpoint_config(aliases=[alias])},
                use_config_proxy=False,
            )
            stack.callback(container.remove, force=True)
            container.start()

        service("upstream", ["python", "-c", fixture], {})
        service("model-proxy", ["python", "-m", "harn.model_proxy"], {
            "OPENAI_API_KEY": "upstream-test-key", "MODEL_RESPONSES_URL": "http://upstream:8080/v1/responses",
        })
        probe = client.containers.run(
            settings.worker_image, ["-ec", """
                . /etc/os-release
                test "$VERSION_ID" = 24.04
                node -v | grep '^v22[.]'
                codex --version | grep -Fx 'codex-cli 0.165.0'
                openspec --version | grep -Fx '2.4.1'
                for alias in api ui; do
                    test "$(git -C repos/$alias show HEAD:README)" = "$alias"
                    if touch repos/$alias/unexpected; then exit 1; fi
                done
                if touch openspec/config.yaml; then exit 1; fi
                touch .codex/probe openspec/changes/task-1/probe
                test -z "${OPENAI_API_KEY+x}${HARN_BOT_TOKEN+x}${GIT_SSH_COMMAND+x}"
                test ! -e /var/run/docker.sock && test ! -e /var/lib/harn/orchestrator.db
                test ! -e /run/secrets/meta_key
            """], entrypoint="sh", mounts=worker_mounts(settings, run), network=net.name,
            user=f"{os.getuid()}:{os.getgid()}", read_only=True, cap_drop=["ALL"], tmpfs={"/tmp": ""},
            remove=True, use_config_proxy=False,
        )
        assert b"codex-cli" in probe and (root / ".codex/probe").is_file()
        assert (root / "openspec/changes/task-1/probe").is_file()

        def remove_worker(run):
            container = RuntimeRunner(client, settings).find(run)
            if container:
                container.remove(force=True)

        runtime = RuntimeRunner(client, settings)
        for expected in ({"questions": ["Which branch?"]}, {"summary": "Drafted for release"}):
            stack.callback(remove_worker, run)
            await process_run(queue, runtime, run)
            container = runtime.find(run)
            assert container is not None
            assert "OPENAI_API_KEY" not in str(container.attrs["Config"]["Env"])
            assert container.attrs["HostConfig"]["ReadonlyRootfs"]
            binds = {m["Destination"]: m["RW"] for m in container.attrs["Mounts"] if m["Type"] == "bind"}
            assert binds == {
                "/task/.codex": True, "/task/openspec/changes/task-1": True,
                "/task/openspec/config.yaml": False, "/task/repos/api": False, "/task/repos/ui": False,
            }
            assert list(container.attrs["NetworkSettings"]["Networks"]) == [net.name]
            async with asyncio.timeout(90):
                while container.status != "exited":
                    await asyncio.sleep(0.2)
                    container.reload()
            await store.engine.dispose()
            store = await open_store()
            queue = DraftQueue(store.engine)
            launched = await queue.next_run(int(time()), 120)
            assert launched.run_id == run.run_id
            await process_run(queue, runtime, launched)
            with sqlite3.connect(db_path) as db:
                state, thread, result, error = db.execute(
                    "SELECT state, thread_id, result, error FROM draft_runs WHERE run_id=?", (run.run_id,)
                ).fetchone()
            assert state == "completed", (error, container.logs().decode()[-3000:])
            assert json.loads(result) == expected
            await process_run(queue, runtime, await queue.next_run(int(time()), 120))
            assert runtime.find(run) is None
            if run.resume_thread:
                assert run.resume_thread == thread
            else:
                while await deliver_one(bot, store):
                    pass
                await handle_update(event(2, "Use the release branch", reply_to_message=event(800).message),
                                    settings, store)
                run = await queue.next_run(int(time()), 120)
                assert run.resume_thread == thread
