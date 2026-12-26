"""Read worker-controlled repositories offline. Authenticate only in a fresh repository."""

import json
import os
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

import docker
from docker.errors import DockerException
from docker.types import Mount
from requests.exceptions import RequestException

from .config import Settings
from .git_transport import GIT_TIMEOUT, WorkspaceError, push_verified, remote_git
from .interfaces import full_sha
from .publication import Batch, Project, PublicationError
from .status import working
from .workspace import checkout_path


class PublicationGit:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.root = settings.workspace_root.absolute()
        self.host = settings.host_workspace_root or self.root

    def offline(self, path: Path, batch: Batch, p: Project, output: Path | None = None):
        if not self.host.is_absolute() or path.resolve(strict=True) != self.root.resolve() / path.relative_to(self.root):
            raise ValueError
        mounts = [Mount("/source", str(self.host / path.relative_to(self.root)), type="bind", read_only=True)]
        if output is None:
            script, args = "inspect_checkouts.py", [batch.source, p.base, "publication"]
        else:
            mounts.append(Mount("/output", str(self.host / output.relative_to(self.root)), type="bind"))
            script, args = "verification_checkout.py", [p.sha, "export"]
        client = docker.from_env()
        try:
            code = Path(__file__).with_name(script).read_text()
            result = client.containers.run(
                self.settings.worker_image, ["-I", "-c", code, *args], entrypoint="python3",
                mounts=mounts, read_only=True, network_mode="none", use_config_proxy=False,
                user=f"{os.getuid()}:{os.getgid()}", cap_drop=["ALL"], security_opt=["no-new-privileges"],
                tmpfs={"/tmp": "rw,nosuid,nodev,mode=1777"} if output else {},
                pids_limit=128, mem_limit=self.settings.implementation_memory_mib * 1024**2,
                remove=True, stderr=False,
            )
            if output is None:
                return json.loads(result)
        finally:
            client.close()

    def preflight(self, batch: Batch) -> None:
        alias = None
        try:
            task = self.root / str(batch.task_id)
            expected = {p.alias for p in batch.projects}
            actual = {path.name for path in (task / "repos").iterdir()}
            if actual != expected:
                missing = sorted(expected - actual)
                raise PublicationError(missing[0] if missing else None, "preflight", "Unexpected checkout set.")
            for p in batch.projects:
                alias = p.alias
                result = self.offline(checkout_path(task, alias), batch, p)
                if not isinstance(result, dict):
                    raise ValueError
                if "error" in result:
                    raise PublicationError(alias, "preflight", result["error"])
                if not p.repository.matches_origin(result["origin"]):
                    raise PublicationError(alias, "preflight", "Unexpected repository origin.")
                if result["sha"] != p.sha:
                    raise PublicationError(alias, "preflight", f"HEAD differs from verified commit {p.sha[:7]}.")
        except (WorkspaceError, DockerException, RequestException, OSError, ValueError, TypeError, KeyError):
            raise PublicationError(alias, "preflight", "Cannot validate the saved checkout offline.") from None

    def tip(self, batch: Batch, project: Project) -> str | None:
        ref = "refs/heads/" + batch.source
        try:
            with TemporaryDirectory() as cwd:
                output = remote_git(project.repository, self.settings, "ls-remote", ("--refs",), ref,
                                    cwd=Path(cwd), failure="Cannot read the task branch.")
            if not output:
                return None
            sha, _, name = output.partition("\t")
            if name == ref and full_sha(sha):
                return sha
        except WorkspaceError as exc:
            raise PublicationError(project.alias, "branch lookup", str(exc)) from None
        except OSError:
            pass
        raise PublicationError(project.alias, "branch lookup", "Unable to confirm the remote task branch.")

    def push(self, batch: Batch, project: Project) -> None:
        alias = project.alias
        operation = "export"
        try:
            source = checkout_path(self.root / str(batch.task_id), alias)
            with TemporaryDirectory() as directory, NamedTemporaryFile(dir=self.root) as pack:
                self.offline(source, batch, project, Path(pack.name))
                bare = Path(directory)
                # Validate the pack without loading the worker's config or any service credentials.
                env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
                       "GIT_ALLOW_PROTOCOL": "", "GIT_NO_REPLACE_OBJECTS": "1"}

                def local(*args, stdin=subprocess.DEVNULL):
                    working(GIT_TIMEOUT + 10)
                    return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", *args],
                                                   cwd=bare, env=env, stdin=stdin, stderr=subprocess.DEVNULL,
                                                   timeout=GIT_TIMEOUT)

                fmt = "sha256" if len(project.sha) == 64 else "sha1"
                local("init", "--bare", "--template=", "--object-format=" + fmt)
                local("index-pack", "--stdin", "--strict", stdin=pack)
                if local("cat-file", "-t", project.sha) != b"commit\n":
                    raise ValueError
                local("merge-base", "--is-ancestor", project.base, project.sha)
                # Export may take minutes. Recheck immediately before sending the single refspec.
                if self.tip(batch, project) is not None:
                    return
                operation = "push"
                push_verified(bare, project.repository, f"{project.sha}:refs/heads/{batch.source}", self.settings)
        except WorkspaceError as exc:
            raise PublicationError(alias, operation, str(exc)) from None
        except (OSError, ValueError, subprocess.SubprocessError, DockerException, RequestException):
            reason = "Check Git write access." if operation == "push" else "Could not export the verified commit."
            raise PublicationError(alias, operation, reason) from None
