"""Run with HARN_TEST_DOCKER=1 after building the worker and orchestrator."""

import asyncio
import hashlib
import json
import os
import sqlite3
import subprocess
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from time import time
from uuid import uuid4
from zipfile import ZipFile

import docker
import pytest

from harn import canonical
from harn.draft_runs import DraftQueue
from harn.drafting import RuntimeRunner, process_run, worker_mounts
from harn.spec_recordings import RecordingQueue
from harn.storage import ProjectBase
from harn.telegram import deliver_one, handle_update
from harn.verification import VerificationRuntime, reconcile
from harn.verification_runs import VerificationQueue
from harn.workspace import ensure_scaffold, task_directory
from tests.test_recording import commit
from tests.fixtures import CATALOG, approval_event, event, write_change


@pytest.mark.skipif(os.getenv("HARN_TEST_DOCKER") != "1", reason="requires built worker and proxy images")
@pytest.mark.asyncio
async def test_worker_and_codex_resume(draft_meta, settings, store, open_store, db_path, tmp_path, catalog, bot):
    settings.workspace_root = tmp_path / "workspaces"
    root = task_directory(settings.workspace_root, 1)
    ensure_scaffold(root, 1)
    fixture_change = write_change(tmp_path / "fixture", 1)
    files = {p.relative_to(fixture_change).as_posix(): p.read_text() for p in fixture_change.rglob("*.md")}
    settings.draft_models = (settings.draft_model, "gpt-5.4")
    files["notes/review.txt"] = "Review from Telegram 🌍\n" * 360
    bases = {}
    for alias in ("api", "ui"):
        checkout = root / "repos" / alias
        subprocess.run(["git", "init", "--quiet", "-b", "ai/task-1", checkout], check=True)
        (checkout / "README").write_text(alias)
        subprocess.run(["git", "add", "README"], cwd=checkout, check=True)
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
                        "commit", "--quiet", "-m", "Base"], cwd=checkout, check=True)
    await handle_update(event(1, "repos: api, ui\nRead two projects"), settings, store)
    for alias in ("api", "ui"):
        checkout = root / "repos" / alias
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout, text=True).strip()
        command = ("grep -q updated README" if alias == "api" else
                   'grep -q repaired README || { echo "missing-fix-$(cat README)" >&2; exit 1; }')
        base = ProjectBase(CATALOG[alias]["url"], "main", sha, "python:3.12-slim", command)
        subprocess.run(["git", "remote", "add", "origin", base.url], cwd=checkout, check=True)
        bases[alias] = await store.save_base(1, alias, base)
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE tasks SET state='SPEC_DRAFTING' WHERE id=1")
    await handle_update(event(2, "/retry"), settings, store)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 120)
    commit(draft_meta, "openspec/specs/other/spec.md", b"Canonical fixture")
    commit(draft_meta, "openspec/specs/token", b"private")
    commit(draft_meta, "openspec/changes/other/proposal.md", b"private")
    await canonical.prepare(queue, run)
    client = docker.from_env()
    with ExitStack() as stack:
        stack.callback(client.close)
        # The rootless daemon's host user owns the fixtures and maps to UID/GID 0 inside its containers.
        security_options = client.info().get("SecurityOptions") or []
        worker_user = "0:0" if "name=rootless" in security_options else f"{os.getuid()}:{os.getgid()}"
        runtime = RuntimeRunner(client, settings, user=worker_user)
        net = client.networks.create("harn-test-" + uuid4().hex, internal=True)
        stack.callback(net.remove)
        settings.worker_network = net.name
        outbound = client.networks.create("harn-impl-" + uuid4().hex)
        stack.callback(outbound.remove)
        settings.implementation_network = outbound.name
        app_image = os.getenv("HARN_TEST_PROXY_IMAGE", "harn-orchestrator:test")
        fixture = Path(__file__).with_name("draft_upstream.py").read_text()

        def service(alias, command, environment):
            container = client.containers.create(
                app_image, command, environment=environment, network=net.name,
                networking_config={net.name: client.api.create_endpoint_config(aliases=[alias])},
                use_config_proxy=False,
            )
            stack.callback(container.remove, force=True)
            if alias == "model-proxy":
                outbound.connect(container, aliases=[alias])
            container.start()

        service("upstream", ["python", "-c", fixture], {
            "DRAFT_FILES": json.dumps(files),
            "DRAFT_MODELS": json.dumps(settings.available_models),
        })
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
                grep -Fx 'Canonical fixture' openspec/specs/other/spec.md
                test ! -e openspec/specs/token && test ! -e openspec/specs/.git
                test ! -e openspec/changes/other && test ! -e openspec/changes/archive
                if touch openspec/specs/other/spec.md; then exit 1; fi
                if touch openspec/config.yaml; then exit 1; fi
                touch .codex/probe openspec/changes/task-1/probe
                test -z "${HARN_GITHUB_TOKEN+x}${HARN_GITHUB_GIT_TOKEN_PATH+x}"
                test -z "${HARN_BITBUCKET_EMAIL+x}${HARN_BITBUCKET_API_TOKEN+x}"
                test -z "${OPENAI_API_KEY+x}${HARN_BOT_TOKEN+x}${GIT_SSH_COMMAND+x}"
                test ! -e /var/run/docker.sock && test ! -e /var/lib/harn/orchestrator.db
                test ! -e /run/secrets/meta_key && test ! -e /run/secrets/github_git_token
            """], entrypoint="sh", mounts=worker_mounts(settings, run), network=net.name,
            user=worker_user, read_only=True, cap_drop=["ALL"], tmpfs={"/tmp": ""},
            remove=True, use_config_proxy=False,
        )
        assert b"codex-cli" in probe and (root / ".codex/probe").is_file()
        assert (root / "openspec/changes/task-1/probe").is_file()

        def remove_worker(run):
            container = runtime.find(run)
            if container:
                container.remove(force=True, v=True)

        results = ({"questions": ["Which branch?"]}, {"summary": "Drafted for release"},
                   {"summary": "Added rollback instructions."})
        first_key = None
        for turn, expected in enumerate(results):
            stack.callback(remove_worker, run)
            await process_run(queue, runtime, run)
            container = runtime.find(run)
            assert container is not None
            command = container.attrs["Config"]["Cmd"]
            assert command[command.index("-m") + 1] == settings.available_models[bool(turn)]
            assert "OPENAI_API_KEY" not in str(container.attrs["Config"]["Env"])
            assert container.attrs["Config"]["User"] == worker_user
            assert container.attrs["HostConfig"]["ReadonlyRootfs"]
            binds = {m["Destination"]: m["RW"] for m in container.attrs["Mounts"] if m["Type"] == "bind"}
            assert binds == {
                "/task/.codex": True, "/task/openspec/changes/task-1": True,
                "/task/openspec/specs": False, "/task/openspec/config.yaml": False, "/task/repos/api": False, "/task/repos/ui": False,
            }
            assert list(container.attrs["NetworkSettings"]["Networks"]) == [net.name]
            if turn == 0:
                assert container.status == "running"
                await store.engine.dispose()
                store = await open_store()
                queue = DraftQueue(store.engine, settings)
                recovered = await queue.next_run(int(time()), 120)
                assert recovered.run_id == run.run_id and recovered.state == "launched"
                assert runtime.find(recovered).id == container.id
                # The running worker keeps the initial model. The clarification
                # and feedback continuations reserve the forum's new selection.
                assert await store.select_model(3, settings.chat_id, settings.available_models[1])
                assert recovered.model == settings.draft_model
            async with asyncio.timeout(90):
                while container.status != "exited":
                    await asyncio.sleep(0.2)
                    container.reload()
            await store.engine.dispose()
            store = await open_store()
            queue = DraftQueue(store.engine, settings)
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
            while (await store.next_reply(int(time()))).source == "command":
                await deliver_one(bot, store)
            bot.send_message.return_value = event(810 + turn).message
            # Reopen SQLite after delivering the summary and before delivering its card.
            await deliver_one(bot, store)
            if turn:
                assert "Context window" in bot.send_message.await_args.kwargs["text"]
            if turn:
                with sqlite3.connect(db_path) as db:
                    deliveries = db.execute(
                        "SELECT kind, message_id FROM draft_events WHERE run_id=? ORDER BY kind", (run.run_id,)
                    ).fetchall()
                assert deliveries == [("card", None), ("summary", 810 + turn)]
            await store.engine.dispose()
            store = await open_store()
            queue = DraftQueue(store.engine, settings)
            bot.send_message.return_value = event(820 + turn).message
            if turn:
                assert await deliver_one(bot, store)
                delivery = bot.send_message.await_args.kwargs
            bot.send_message.return_value = event(830 + turn).message
            while await deliver_one(bot, store):
                pass
            if turn:
                assert "Context window" not in delivery["text"]
                read, approve = delivery["reply_markup"].inline_keyboard[0]
                with sqlite3.connect(db_path) as db:
                    deliveries = db.execute(
                        "SELECT kind, message_id FROM draft_events WHERE run_id=? ORDER BY kind", (run.run_id,)
                    ).fetchall()
                assert deliveries == [("card", 820 + turn), ("summary", 810 + turn)]
                reader_id = 840 + turn
                bot.send_message.return_value = event(reader_id).message
                await handle_update(approval_event(10 + turn, read.callback_data, message_id=820 + turn, topic=10),
                                    settings, store, bot)
                listing = bot.send_message.await_args.kwargs
                more = next(item for row in listing["reply_markup"].inline_keyboard for item in row if item.text == "More")
                await handle_update(approval_event(40 + turn, more.callback_data, message_id=reader_id, topic=10),
                                    settings, store, bot)
                listing = bot.edit_message_text.await_args.kwargs
                path = "design.md" if turn == 2 else "notes/review.txt"
                file = next(item for row in listing["reply_markup"].inline_keyboard for item in row if path in item.text)
                # Reading must use the saved bytes even with different source files on disk.
                (root / "openspec/changes/task-1" / path).write_text("Edited in the workspace")
                await handle_update(approval_event(20 + turn, file.callback_data, message_id=reader_id, topic=10),
                                    settings, store, bot)
                page = bot.edit_message_text.await_args.kwargs
                assert page["message_id"] == reader_id
                if turn == 1:
                    assert "Review from Telegram 🌍" in page["text"]
                    next_page = next(item for row in page["reply_markup"].inline_keyboard for item in row
                                     if item.text == "Next")
                    await handle_update(approval_event(31, next_page.callback_data, message_id=reader_id, topic=10),
                                        settings, store, bot)
                    assert "2/3" in bot.edit_message_text.await_args.kwargs["text"]

            if turn == 2:
                with sqlite3.connect(db_path) as db:
                    data, digest = db.execute("SELECT archive, sha256 FROM draft_revisions WHERE revision=2").fetchone()
                assert "revision v2" in delivery["text"] and digest not in delivery["text"]
                assert digest == hashlib.sha256(data).hexdigest()
                with ZipFile(BytesIO(data)) as archive:
                    assert "rollback instructions" in page["text"]
                    assert page["text"].split("\n\n", 2)[2] == archive.read("design.md").decode()
                assert first_key
                await handle_update(approval_event(8, first_key, message_id=821, topic=10), settings, store, bot)
                assert (await store.task(-42, 10)).state == "WAITING_APPROVAL"
                approval = approval_event(9, approve.callback_data, message_id=822, topic=10)
                await handle_update(approval, settings, store, bot)
                await store.engine.dispose()
                store = await open_store()
                await handle_update(approval, settings, store, bot)
                with sqlite3.connect(db_path) as db:
                    assert db.execute("SELECT task_id, revision, sha256 FROM draft_approvals").fetchall() == [(1, 2, digest)]
                    assert db.execute("SELECT DISTINCT thread_id FROM draft_runs").fetchall() == [(thread,)]
                task = await store.task(-42, 10)
                assert (task.id, task.state) == (1, "RECORDING_SPEC")
                assert await store.project_bases(1) == bases
                for alias, base in bases.items():
                    checkout = root / "repos" / alias
                    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout).decode().strip() == base.sha
                    assert not subprocess.check_output(["git", "status", "--porcelain"], cwd=checkout)
            else:
                if turn:
                    first_key = approve.callback_data
                reply_to = 821 if turn else 810
                answer = "Add rollback instructions" if turn else "Use the release branch"
                await handle_update(event(4 + turn, answer, reply_to_message=event(reply_to).message),
                                    settings, store)
                if turn:
                    while await deliver_one(bot, store):
                        pass
                    retired = bot.edit_message_reply_markup.await_args.kwargs
                    assert retired["message_id"] == 821
                    assert retired["reply_markup"].inline_keyboard == [[read]]
                    await handle_update(approval_event(32, read.callback_data, message_id=821, topic=10),
                                        settings, store, bot)
                    assert "Choose a file" in bot.send_message.await_args.kwargs["text"]
                    await handle_update(approval_event(33, more.callback_data, message_id=reader_id, topic=10),
                                        settings, store, bot)
                    assert "notes/review.txt" in bot.edit_message_text.await_args.kwargs["text"]
                run = await queue.next_run(int(time()), 120)
                assert run.resume_thread == thread

        settings.implementation_memory_mib = 704
        recording = RecordingQueue(store.engine)
        await recording.finish(await recording.next_recording(), commit=("a" * 40, "https://example.org/spec"))
        queue = DraftQueue(store.engine, settings)
        run = await queue.next_run(int(time()), 180)
        assert run.implementing and run.resume_thread is None
        stack.callback(remove_worker, run)
        await process_run(queue, runtime, run)
        worker = runtime.find(run)
        assert worker and list(worker.attrs["NetworkSettings"]["Networks"]) == [outbound.name]
        assert worker.attrs["HostConfig"]["Memory"] == settings.implementation_memory_mib * 1024**2
        scratch, = [m for m in worker.attrs["Mounts"] if m["Destination"] == "/tmp"]
        assert scratch["Type"] == "volume" and scratch["RW"]
        binds = {m["Destination"]: m["RW"] for m in worker.attrs["Mounts"] if m["Type"] == "bind"}
        assert binds == {
            "/task/.codex": True, "/task/openspec/changes/task-1": True, "/task/openspec/config.yaml": False,
            "/task/repos/api": True, "/task/repos/ui": True,
        }
        await store.engine.dispose()
        assert worker.wait(timeout=150)["StatusCode"] == 0, worker.logs()[-3000:]
        store = await open_store()
        queue = DraftQueue(store.engine, settings)
        recovered = await queue.next_run(int(time()), 180)
        assert recovered.run_id == run.run_id and recovered.initialized
        await process_run(queue, runtime, recovered)
        task = await store.task(-42, 10)
        assert task.state == "VERIFYING", (task.failure, worker.logs()[-3000:])
        assert "Node assertion passed" in task.implementation_notice
        assert bases["ui"].sha[:7] in task.implementation_notice
        assert "[x]" in (root / "openspec/changes/task-1/tasks.md").read_text()
        checkout = root / "repos/api"
        assert subprocess.check_output(["git", "log", "-1", "--format=%an"], cwd=checkout) == b"harn\n"
        api_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout).decode().strip()
        assert api_head[:7] in task.implementation_notice
        await process_run(queue, runtime, await queue.next_run(int(time()), 180))
        assert await queue.next_run(int(time()), 180) is None
        with pytest.raises(docker.errors.NotFound):
            client.volumes.get(scratch["Name"])

        checks = VerificationQueue(store.engine)
        verifier = VerificationRuntime(client, settings)

        async def verify_all():
            async with asyncio.timeout(60):
                while check := await checks.next_run(int(time()), 60):
                    if check.state == "reserved":
                        stack.callback(verifier.cleanup, check)
                    await reconcile(checks, verifier, check)
                    await asyncio.sleep(0.1)
            return await store.task(-42, 10)

        failed = await verify_all()
        assert failed.state == "FAILED" and failed.failure.project == "ui"
        assert "missing-fix-ui" not in failed.verification
        await handle_update(event(100, "/retry"), settings, store)
        repair = await queue.next_run(int(time()), 120)
        async with store.engine.connect() as conn:
            implementation_thread = (await conn.exec_driver_sql("SELECT thread_id FROM draft_runs WHERE run_id=?",
                                                                 (run.run_id,))).scalar_one()
        assert implementation_thread != thread and repair.resume_thread == implementation_thread
        assert repair.spec_commit == run.spec_commit
        assert "missing-fix-ui" in repair.input
        stack.callback(remove_worker, repair)
        await process_run(queue, runtime, repair)
        worker = runtime.find(repair)
        assert worker.wait(timeout=100)["StatusCode"] == 0, worker.logs()[-3000:]
        await process_run(queue, runtime, await queue.next_run(int(time()), 120))
        await process_run(queue, runtime, await queue.next_run(int(time()), 120))
        final = await verify_all()
        assert final.state == "PUBLISHING", final
        with sqlite3.connect(db_path) as db:
            records = db.execute("SELECT implementation_id, alias, state, sha FROM verification_runs ORDER BY rowid").fetchall()
        assert [r[:3] for r in records] == [
            (run.run_id, "api", "passed"), (run.run_id, "ui", "failed"),
            (repair.run_id, "api", "passed"), (repair.run_id, "ui", "passed")]
        assert records[0][3] == records[2][3] and records[1][3] != records[3][3]


@pytest.mark.skipif(os.getenv("HARN_TEST_DOCKER") != "1", reason="requires Docker")
def test_repair_input_mounts(settings, tmp_path):
    from types import SimpleNamespace

    from harn import spec_repair_files
    from tests.test_finalization import BASE_SPEC, CANONICAL, FILES

    settings.workspace_root = tmp_path / "workspaces"
    run = SimpleNamespace(token=uuid4().hex)
    archive = SimpleNamespace(spec_paths=[BASE_SPEC], repo=SimpleNamespace(files=FILES))
    other = "openspec/specs/other/spec.md"
    spec_repair_files.populate(settings, run, archive, {BASE_SPEC: CANONICAL.encode(), other: b"Read only"})
    client = docker.from_env()
    try:
        rootless = "name=rootless" in (client.info().get("SecurityOptions") or [])
        client.containers.run(
            "python:3.12-slim", ["-ec", f"""
                grep -F 'Read only' /task/inputs/live/{other}
                if touch /task/inputs/live/{other}; then exit 1; fi
                if touch /task/inputs/live/{BASE_SPEC}; then exit 1; fi
                if touch /task/inputs/approved/tasks.md; then exit 1; fi
                if touch /task/canonical/unrelated; then exit 1; fi
                test ! -e /task/canonical/{other}
                echo changed >> /task/canonical/{BASE_SPEC}
            """], entrypoint="sh", mounts=spec_repair_files.mounts(settings, run), network_mode="none",
            user="0:0" if rootless else f"{os.getuid()}:{os.getgid()}", read_only=True,
            cap_drop=["ALL"], remove=True, use_config_proxy=False,
        )
        folder = spec_repair_files.workspace(settings, run.token)
        assert (folder / "canonical" / BASE_SPEC).read_bytes().endswith(b"changed\n")
        assert (folder / "inputs/live" / BASE_SPEC).read_bytes() == CANONICAL.encode()
    finally:
        client.close()
