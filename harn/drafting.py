"""Run one recoverable Codex container against a task's isolated workspace."""

import asyncio
import fcntl
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import time

import docker
from docker.errors import ContainerError, DockerException, ImageNotFound, NotFound
from docker.types import LogConfig, Mount
from requests.exceptions import RequestException
from sqlalchemy.exc import OperationalError

from . import canonical, rebase_agent, spec_repair_agent, spec_repair_files, start_modes
from .config import Settings
from .draft_runs import DraftError, DraftQueue, Run
from .interfaces import RunEvent
from .turns import draft_result as draft_result
from .turns import process_turn, publish_review, question_snapshot
from .implementation import implementation_prompt
from .status import checkpoint, retrying
from .storage import Store
from .workspace import WorkspaceError, checkout_path, repository_identity


log = logging.getLogger(__name__)
RUN_SECONDS = 30 * 60
AgentTurn = rebase_agent.Turn | spec_repair_agent.Turn


def codex_command(run: Run | AgentTurn) -> list[str]:
    if run.model is None:
        raise DraftError("The Codex reservation has no saved model.")
    command = ["exec", "--sandbox", "danger-full-access"]
    if run.resume_thread:
        command.append("resume")
    command.extend(["--json", "--skip-git-repo-check", "--ignore-user-config", "-m", run.model,
                    "-c", 'model_provider="harn"', "-c", 'model_providers.harn.name="harn"',
                    "-c", 'model_providers.harn.base_url="http://model-proxy:8080/v1"',
                    "-c", f'model_providers.harn.http_headers.X-Harn-Task-Id="{run.task_id}"',
                    "-c", 'model_providers.harn.wire_api="responses"'])
    if run.resume_thread:
        command.append(run.resume_thread)
    if isinstance(run, AgentTurn):
        return [*command, "--", run.input]
    if run.implementing:
        return [*command, "--", implementation_prompt(run)]
    if run.asking:
        if not run.resume_thread:
            raise DraftError("The task agent conversation is unavailable.")
        prompt = (
            f"Answer the member's question in English about the reviewed revision v{run.revision} "
            f"in openspec/changes/task-{run.task_id}/. Use its read-only contents, the selected project "
            "sources and the saved conversation. This is a question turn, not drafting or implementation. "
            "Do not edit files or start work. If asked for edits, explain how to turn /ask off and send "
            'ordinary feedback in the topic to request a revision. Return only JSON: {"answer":"..."}.\n\n'
            f"Member's question:\n{run.input}"
        )
        return [*command, "--", prompt]
    if run.conversing:
        if run.stage == start_modes.EXPLORE:
            instructions = ('Explore the task before drafting. Inspect the selected projects, surface relevant trade-offs '
                            'and open questions, and answer the member’s follow-ups. Return only JSON: '
                            '{"questions":["..."]} whenever any clarification remains, including after a follow-up. '
                            'Return {"answer":"..."} only when no clarification remains.')
        else:
            instructions = ('Answer the member’s input using the selected projects and any saved conversation. '
                            'Do not require a decision or lead an exploration. Return only JSON: {"answer":"..."}.')
        return [*command, "--", f"{instructions}\nUse English. The projects under repos/ are read-only: "
                f"{json.dumps(run.projects)}. Do not edit files, draft a specification or start implementation.\n\n"
                f"Member input:\n{run.input}"]
    prompt = (
        f"Draft the shared OpenSpec change in openspec/changes/task-{run.task_id}/. "
        f"Read the selected projects under repos/: {json.dumps(run.projects)}. "
        "Read /task/openspec/specs/ first. These read-only meta-repository specs are the canonical "
        "requirements. Project specs are additional behavioral context only. Use ADDED with the complete "
        "final requirement if it exists only in a project or is new. For MODIFIED copy the exact current "
        "canonical requirement header and update its full text, retaining all existing scenarios by name. "
        "Re-read the mounted specs on every turn, even when resuming. "
        "If returning from implementation, revise the specification for fresh approval, preserve partial "
        "project work and do not resume implementation yet. "
        "Use English and produce proposal.md, design.md, specs and tasks.md. "
        "When revising a draft, summarize the edits made in response to the member's feedback. "
        'Return only JSON: {"questions":["..."]} if clarification is needed, '
        'or {"summary":"..."} when the draft is ready for review.\n\n' + run.input
    )
    return [*command, "--", prompt]


def worker_mounts(settings: Settings, run: Run, *, inspect: bool = False) -> list[Mount]:
    root = settings.workspace_root.absolute()
    task = root / str(run.task_id)
    host = settings.host_workspace_root or root
    change = Path(f"openspec/changes/task-{run.task_id}")
    paths = [(task / ".codex", Path(".codex"), False)]
    if not run.conversing:
        paths.extend([(task / "openspec/config.yaml", Path("openspec/config.yaml"), True),
                      (question_snapshot(root, run) if run.asking else task / change, change, run.asking)])
    if run.stage == "SPEC_DRAFTING":
        paths.append((canonical.folder(root, run), Path("openspec/specs"), True))
    if inspect:
        paths = []
    paths.extend((path, path.relative_to(task), inspect or not run.implementing)
                 for path in (checkout_path(task, alias) for alias in run.projects))
    mounts = []
    for path, target, readonly in paths:
        relative = path.relative_to(root)
        if path.resolve(strict=True) != root.resolve() / relative or not host.is_absolute():
            raise DraftError("Check the task workspace bind paths.")
        mounts.append(Mount(str(Path("/task") / target), str(host / relative),
                            type="bind", read_only=readonly))
    return mounts


class RuntimeRunner:
    def __init__(self, client: docker.DockerClient, settings: Settings, *, user: str | None = None):
        self.client = client
        self.settings = settings
        self.user = user if user is not None else f"{os.getuid()}:{os.getgid()}"

    def find(self, run: Run | AgentTurn):
        try:
            return self.client.containers.get(f"harn-draft-{run.run_id}")
        except NotFound:
            return None

    def create(self, run: Run | AgentTurn):
        try:
            if isinstance(run, spec_repair_agent.Turn):
                mounts = spec_repair_files.mounts(self.settings, run)
            elif isinstance(run, rebase_agent.Turn):
                mounts = rebase_agent.mounts(self.settings, run)
            else:
                mounts = worker_mounts(self.settings, run)
        except (OSError, WorkspaceError) as exc:
            raise DraftError("The prepared workspace could not be mounted.") from exc
        network = self.settings.implementation_network if run.implementing else self.settings.worker_network
        options = {"tmpfs": {"/tmp": "rw,nosuid,nodev,mode=1777"}}
        if run.implementing:
            # Dependency archives, caches and build trees can exceed the host's RAM.
            mounts.append(Mount("/tmp", source="", type="volume"))
            options = {
                "mem_limit": self.settings.implementation_memory_mib * 1024**2,
                "environment": {
                    "GIT_AUTHOR_NAME": "harn", "GIT_COMMITTER_NAME": "harn",
                    "GIT_AUTHOR_EMAIL": "harn@localhost", "GIT_COMMITTER_EMAIL": "harn@localhost",
                },
            }
        try:
            self.client.networks.get(network)
        except NotFound as exc:
            raise DraftError(f"Worker network '{network}' is missing. Check the model-proxy Compose project.") from exc
        image = self.settings.worker_image
        try:
            return self.client.containers.create(
                image, codex_command(run),
                name=f"harn-draft-{run.run_id}", network=network,
                mounts=mounts, read_only=True, **options,
                user=self.user, cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
                log_config=LogConfig(type="json-file"), use_config_proxy=False, detach=True,
            )
        except ImageNotFound as exc:
            raise DraftError(f"Worker image '{image}' is missing. Run 'docker compose build worker'.") from exc

    def inspect_heads(self, run: Run) -> dict[str, str]:
        # Repository-local config is untrusted. Never invoke Git on these paths
        # in the orchestrator, which can access deployment keys and the socket.
        try:
            script = Path(__file__).with_name("inspect_checkouts.py").read_text()
            bases = {alias: base["sha"] for alias, base in run.bases.items()}
            output = self.client.containers.run(
                self.settings.worker_image, ["-I", "-c", script, f"ai/task-{run.task_id}", json.dumps(bases)],
                entrypoint="python3", network_mode="none", mounts=worker_mounts(self.settings, run, inspect=True),
                user=self.user, read_only=True, cap_drop=["ALL"], security_opt=["no-new-privileges"],
                remove=True, use_config_proxy=False, stderr=False,
            )
            return checked_heads(run, json.loads(output))
        except (OSError, ValueError, WorkspaceError, ContainerError, ImageNotFound) as exc:
            raise DraftError("Offline Git inspection failed. Check the worker image and checkouts.") from exc


def checked_heads(run: Run, checks: dict) -> dict[str, str]:
    if not isinstance(checks, dict) or set(checks) != set(run.projects):
        raise DraftError("Missing Git inspection results.")
    heads = {}
    for alias, check in checks.items():
        if not isinstance(check, dict):
            raise DraftError(f"{alias}: Invalid Git inspection result.")
        if "error" in check:
            raise DraftError(f"{alias}: {check['error']}")
        if not isinstance(check.get("origin"), str) or not isinstance(check.get("sha"), str):
            raise DraftError(f"{alias}: Missing origin or commit SHA.")
        try:
            if repository_identity(check["origin"]) != repository_identity(run.bases[alias]["url"]):
                raise DraftError(f"{alias}: Unexpected origin.")
        except WorkspaceError as exc:
            raise DraftError(f"{alias}: Invalid origin.") from exc
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", check["sha"]):
            raise DraftError(f"{alias}: Invalid commit SHA.")
        heads[alias] = check["sha"]
    return heads


@dataclass
class DockerTurn:
    """One reconciliation pass. The SDK handle never leaves this adapter."""

    runner: RuntimeRunner
    container: object | None = None

    def observe(self, run: Run | AgentTurn) -> RunEvent:
        self.container = container = self.runner.find(run)
        if container is None:
            return RunEvent("missing")
        status = container.status
        if status == "created" or (status == "running" and (run.thread_id or run.resume_thread)):
            return RunEvent(status)
        output = container.logs(stderr=False)
        if status not in {"exited", "dead"}:
            return RunEvent("running", output)
        state = container.attrs["State"]
        failure = None
        if datetime.fromisoformat(state["FinishedAt"]).timestamp() > run.deadline:
            failure = "The Codex worker timed out."
        elif state.get("OOMKilled"):
            failure = ("Docker reported an out-of-memory kill in the Codex worker. "
                       "Check worker and host memory before retrying.")
        elif state["ExitCode"] != 0 or status == "dead":
            failure = f"Codex exited with code {state['ExitCode']}."
        return RunEvent("finished", output, failure)

    def create(self, run):
        self.container = self.runner.create(run)

    def start(self, run):
        self.container.start()

    def stop(self, run):
        self.container.stop(timeout=5)

    def cleanup(self, run):
        container = self.runner.find(run)
        if container is not None:
            if container.status in ("running", "paused", "restarting"):
                container.remove(v=True, force=True)
            else:
                container.remove(v=True)

    def inspect_heads(self, run):
        return self.runner.inspect_heads(run)


async def process_run(queue: DraftQueue, runtime: RuntimeRunner, run: Run) -> None:
    await process_turn(queue, DockerTurn(runtime), run, queue.settings)


async def run_drafting(settings: Settings, store: Store) -> None:
    # A second poller may observe the same reservation for recovery. Only one
    # process can inspect and start its container, including during a restart.
    lock_path = settings.database_path.with_name(settings.database_path.name + ".draft.lock")
    with lock_path.open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(1)
        await schedule(settings, DraftQueue(store.engine, settings))


async def adopt_review(settings: Settings, queue: DraftQueue) -> None:
    saved = await queue.pending_review()
    if saved:
        await publish_review(settings, queue, saved.run_id, saved.task_id, json.loads(saved.result), legacy=True)


async def schedule(settings: Settings, queue: DraftQueue) -> None:
    client = None
    delay = 1
    try:
        while True:
            run = None
            try:
                await adopt_review(settings, queue)
                run = await spec_repair_agent.next_turn(queue.engine, int(time()), RUN_SECONDS)
                if not run:
                    run = await queue.next_run(int(time()), RUN_SECONDS)
                if not run:
                    run = await rebase_agent.next_turn(queue.engine, int(time()), RUN_SECONDS)
                if run:
                    if client is None:
                        client = await asyncio.to_thread(docker.from_env)
                    runner = RuntimeRunner(client, settings)
                    if isinstance(run, spec_repair_agent.Turn):
                        await spec_repair_agent.process(queue.engine, DockerTurn(runner), run, settings.workspace_root)
                    elif isinstance(run, rebase_agent.Turn):
                        await rebase_agent.process(queue.engine, DockerTurn(runner), run, settings.workspace_root)
                    else:
                        await process_run(queue, runner, run)
            except (OperationalError, DockerException, RequestException) as exc:
                # A lost Docker reply can follow a successful create, start or remove.
                context = f"task={run.task_id} run={run.run_id} state={run.state}" if run else "polling queue"
                if isinstance(exc, OperationalError):
                    source, reason = "SQLite", exc.orig  # Omit SQL and bound task data.
                else:
                    source = "Docker API" if client is not None else "Docker connection"
                    reason = exc
                delay = min(2 * delay, 30)
                retrying(delay)
                log.warning("Codex scheduler %s error (%s): %s: %s. Retrying in %ss.",
                            source, context, type(reason).__name__, reason, delay)
            else:
                delay = 1
                checkpoint()
            await asyncio.sleep(delay)
    finally:
        if client:
            client.close()
