"""Reconcile verification resources from the SQLite journal on a single host."""

import asyncio
import fcntl
import logging
import re
from datetime import datetime
from pathlib import Path
from time import time

import docker
from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from docker.types import LogConfig, Mount
from requests.exceptions import RequestException
from sqlalchemy.exc import OperationalError

from .config import Settings
from .interfaces import Blocked
from .rebase_git import directory
from .status import checkpoint, retrying
from .verification_images import maintain, resolve_image
from .verification_profiles import DependencyError, ImageError
from .verification_runs import Check, Result, VerificationQueue
from .workspace import WorkspaceError, checkout_path


log = logging.getLogger(__name__)
CHECK_SECONDS = 1800
LABEL = "harn.verification.run"
LIMIT = 8192
# APT switches to _apt for downloads and dpkg manages file ownership and modes.
PACKAGE_CAPABILITIES = ["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"]


def diagnostic(output: bytes, token: str) -> str:
    text = output.decode(errors="replace").replace("\0", "").replace(token, "[redacted]")
    text = re.sub(r"(?i)(bearer\s+|(?:password|token|secret|api[_-]?key)\s*[:=]\s*)\S+",
                  r"\1[redacted]", text)
    text = re.sub(r"(https?://)[^/\s]+@", r"\1[redacted]@", text)
    return ("[truncated]\n" if len(text) > LIMIT else "") + text[-LIMIT:]


class SetupError(Exception):
    """Safe diagnostic for the topic."""


class VerificationRuntime:
    def __init__(self, client: docker.DockerClient, settings: Settings, lock_fd: int | None = None):
        self.client = client
        self.settings = settings
        self.lock_fd = lock_fd

    def resource(self, collection, check, suffix="", *, cleanup=False):
        name = "harn-verify-" + check.run_id + suffix
        try:
            obj = collection.get(name)
        except NotFound:
            return None
        attrs = obj.attrs
        labels = attrs.get("Config", attrs).get("Labels") or {}
        if labels.get(LABEL) != check.run_id:
            if cleanup:
                return None
            raise SetupError("Verification resource ownership mismatch.")
        return obj

    def create(self, check, helper=False, *, image_id=None):
        client = self.client
        name = "harn-verify-" + check.run_id
        labels = {LABEL: check.run_id}
        volume = self.resource(client.volumes, check)
        if helper and volume is None:
            volume = client.volumes.create(name=name, labels=labels)
        if volume is None:
            raise SetupError("The verification checkout volume is missing.")
        mounts = [Mount("/checkout", volume.name, type="volume", no_copy=True)]
        if helper:
            root = self.settings.workspace_root.absolute()
            source = (directory(root, check.rebase) / "checkout" if check.rebase
                      else checkout_path(root / str(check.task_id), check.alias))
            relative = source.relative_to(root)
            host = self.settings.host_workspace_root or root
            if not host.is_absolute() or source.resolve(strict=True) != root.resolve() / relative:
                raise SetupError("Invalid checkout path.")
            mounts.append(Mount("/source", str(host / relative), type="bind", read_only=True))
            network = "none"
            name += "-checkout"
            image = self.settings.worker_image
            script = Path(__file__).with_name("verification_checkout.py").read_text()
            entry, command = "python3", ["-I", "-c", script, check.sha]
        else:
            if not self.resource(client.networks, check):
                client.networks.create(name, labels=labels)
            network = name
            if check.image.startswith("build://") and not image_id:
                raise SetupError("Missing resolved verification image.")
            image = image_id or check.image
            entry, command = "/bin/sh", ["-c", check.command]
        install_packages = not helper and not image_id and check.alias in self.settings.verification_package_projects
        return client.containers.create(
            image, command, entrypoint=entry, working_dir="/checkout", name=name, labels=labels,
            mounts=mounts, network_mode=network, use_config_proxy=False, detach=True, auto_remove=False,
            user="0:0", cap_drop=["ALL"], cap_add=PACKAGE_CAPABILITIES if install_packages else [],
            security_opt=["no-new-privileges"], read_only=helper,
            mem_limit=self.settings.implementation_memory_mib * 1024**2, pids_limit=256,
            nano_cpus=1_000_000_000, log_config=LogConfig(type="json-file", config={"max-size": "1m", "max-file": "2"}),
        )

    def prepare(self, check: Check):
        """Return a completed helper when a trusted profile needs image resolution."""
        containers = self.client.containers
        if self.resource(containers, check):
            return True
        if time() >= check.deadline:
            raise SetupError("Verification timed out during setup.")
        helper = self.resource(containers, check, "-checkout")
        if helper is None:
            helper = self.create(check, helper=True)
            helper.start()
            return False
        if helper.status == "created":
            helper.start()
            return False
        if helper.status == "running":
            return False
        state = helper.attrs["State"]
        if helper.status != "exited" or state.get("ExitCode") != 0 or state.get("OOMKilled") or state.get("Error"):
            raise SetupError("Offline checkout failed. Check the saved SHA and local Git objects.")
        if check.image.startswith("build://"):
            return helper
        self.create(check)
        return True

    def observe(self, check: Check) -> Result | None:
        container = self.resource(self.client.containers, check)
        if container is None:
            raise SetupError("The launched verification container is missing.")
        state = container.attrs.get("State")
        if not isinstance(state, dict):
            raise SetupError("Invalid verification container state.")
        if container.status in ("created", "running"):
            if time() >= check.deadline:
                if container.status == "created":
                    raise SetupError("Verification timed out before launch.")
                container.kill()
                return None
            if container.status == "created":
                container.start()
            return None
        code = state.get("ExitCode")
        if type(code) is not int or not 0 <= code <= 255:
            code = None
        try:
            output = container.logs(stdout=True, stderr=True)
        except APIError as exc:
            if exc.status_code in (502, 503, 504):
                raise
            return Result(code, "", "Could not collect verification logs.")
        if not isinstance(output, bytes):
            return Result(code, "", "Invalid verification logs.")
        reason = None
        try:
            finished = datetime.fromisoformat(state["FinishedAt"]).timestamp()
            if container.status != "exited" or state.get("Error") or finished <= 0:
                reason = "Invalid verification container result."
            elif state.get("OOMKilled"):
                reason = "Verification ran out of memory."
            elif finished > check.deadline:
                reason = "Verification timed out."
        except (ValueError, KeyError, TypeError, OverflowError, OSError):
            reason = "Invalid verification completion time."
        seconds = None
        if not reason and state.get("StartedAt"):
            try:
                seconds = max(0, finished - datetime.fromisoformat(state["StartedAt"]).timestamp())
            except (ValueError, TypeError, OverflowError, OSError):
                pass
        return Result(code, diagnostic(output, self.settings.bot_token.get_secret_value()), reason, seconds=seconds)

    def cleanup(self, check: Check) -> None:
        for suffix in ("", "-checkout"):
            container = self.resource(self.client.containers, check, suffix, cleanup=True)
            if container:
                container.remove(force=True, v=True)
        for collection in (self.client.volumes, self.client.networks):
            obj = self.resource(collection, check, cleanup=True)
            if obj:
                obj.remove()


async def reconcile(queue: VerificationQueue, runtime: VerificationRuntime, check: Check) -> None:
    if check.state in ("passed", "failed"):
        await asyncio.to_thread(runtime.cleanup, check)
        await queue.cleaned(check)
        if check.profile:
            try:
                await maintain(queue, runtime)
            except (DockerException, RequestException, OSError) as exc:
                log.warning("Verification cache cleanup deferred after %s.", type(exc).__name__)
        return
    if not await queue.active(check):
        return
    try:
        if check.state == "reserved":
            ready = await asyncio.to_thread(runtime.prepare, check)
            if not ready:
                return
            if ready is not True:
                image_id = await resolve_image(queue, runtime, check, ready)
                if not image_id or not await queue.active(check):
                    return
                if time() >= check.deadline:
                    raise SetupError("Verification timed out preparing the image.")
                await asyncio.to_thread(runtime.create, check, image_id=image_id)
            await queue.launched(check)
            return
        result = await asyncio.to_thread(runtime.observe, check)
    except DependencyError as exc:
        result = Result(None, "", defect=str(exc))
    except (SetupError, ImageError) as exc:
        result = Result(None, "", str(exc))
    except ImageNotFound:
        result = Result(None, "", "Required Docker image is unavailable.")
    except APIError as exc:
        if exc.status_code in (409, 502, 503, 504) and not check.profile:
            raise
        result = Result(None, "", "Docker could not set up or run the verification check.")
    except (DockerException, RequestException):
        if not check.profile:
            raise
        result = Result(None, "", "Docker connection failed during verification.")
    except (Blocked, WorkspaceError, OSError, RuntimeError):
        result = Result(None, "", "Unable to prepare the saved checkout.")
    if result is not None:
        await queue.finish(check, result)


async def run_verification(settings: Settings, queue: VerificationQueue) -> None:
    lock_path = settings.database_path.with_name(settings.database_path.name + ".verify.lock")
    with lock_path.open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(1)
        client = None
        try:
            while True:
                try:
                    check = await queue.next_run(int(time()), CHECK_SECONDS)
                    if check:
                        if client is None:
                            try:
                                client = await asyncio.to_thread(docker.from_env)
                            except (DockerException, RequestException):
                                if check.profile and check.state in ("reserved", "launched"):
                                    await queue.finish(check, Result(None, "", "Docker is unavailable."))
                                raise
                        await reconcile(queue, VerificationRuntime(client, settings, lock.fileno()), check)
                except (OperationalError, DockerException, RequestException) as exc:
                    retrying(5)
                    log.warning("Verification scheduler will retry after %s.", type(exc).__name__)
                    await asyncio.sleep(4)
                else:
                    checkpoint()
                await asyncio.sleep(1)
        finally:
            if client:
                client.close()
