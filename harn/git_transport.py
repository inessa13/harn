"""Shared Git commands for project checkouts and provider branch resolution."""

import os
import re
import shlex
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory, TemporaryFile
from typing import NamedTuple

from .config import Settings
from .git_urls import Host, Repository
from .interfaces import full_sha
from .status import working

GIT_TIMEOUT = 300


class WorkspaceError(Exception):
    pass


class PushRejected(WorkspaceError):
    """The remote definitely refused the single ref update."""


class Branch(NamedTuple):
    name: str
    sha: str


def git_environment(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("HARN_")}
    return {**env, "GIT_TERMINAL_PROMPT": "0", **extra}


class GitAccess(NamedTuple):
    url: str
    options: tuple[str, ...]
    env: dict[str, str]

    def failure(self, command: str, stderr: bytes, fallback: str) -> str:
        if not self.url.startswith("https://bitbucket.org/"):
            return fallback
        error = stderr.lower()
        if any(part in error for part in (
            b"authentication failed", b"returned error: 401", b"could not read username",
            b"could not read password", b"invalid bitbucket token", b"invalid credentials",
        )):
            reason = "Bitbucket authentication failed. Check HARN_BITBUCKET_API_TOKEN and repository permissions."
        elif any(part in error for part in (
            b"returned error: 403", b"returned error: 404", b"repository not found", b"repository access denied",
            b"repository does not exist", b"repository either does not exist", b"you may not have access",
            b"write access", b"permission denied",
        )):
            reason = "Check the Bitbucket repository path and access permissions."
        elif b"couldn't find remote ref" in error:
            reason = "The remote branch does not exist."
        elif any(part in error for part in (
            b"could not resolve", b"failed to connect", b"connection reset", b"timed out",
            b"network is unreachable", b"ssl certificate", b"tls connection",
        )):
            reason = "Network or TLS failure. Check connectivity to Bitbucket."
        else:
            reason = fallback
        return f"git {command} (HTTPS) {self.url}. {reason}"


def _isolated_environment() -> dict[str, str]:
    # Exclude inherited URL rewrites, helpers, askpass, tracing and Git config overrides.
    return {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https"}


@contextmanager
def git_access(repo: Repository, settings: Settings | None, *, github_push: bool = False):
    """Keep the credential alive only for this invocation in an orchestrator-owned directory."""
    with ExitStack() as stack:
        token_path = None
        if settings is not None and repo.host == Host.BITBUCKET:
            token = settings.bitbucket_api_token.get_secret_value().strip()
            if token:
                # Linux can expose an anonymous file to the helper. Even SIGKILL
                # then leaves no token on the orchestrator filesystem.
                if sys.platform == "linux":
                    secret = stack.enter_context(TemporaryFile(dir="/tmp"))
                    token_path = f"/proc/{os.getpid()}/fd/{secret.fileno()}"
                else:
                    secret = stack.enter_context(NamedTemporaryFile(dir="/tmp", prefix="harn-git-"))
                    token_path = secret.name
                secret.write(token.encode())
                secret.flush()
        elif (github_push and settings is not None and settings.github_git_token_path is not None
              and repo.host == Host.GITHUB and repo.remote.lower().startswith("https://")):
            token_path = str(settings.github_git_token_path)
        if token_path is None:
            yield GitAccess(repo.remote, (), git_environment(LC_ALL="C"))
            return

        path = repo.path + ".git"
        helper = Path(__file__).with_name("git_credential.py")
        command = shlex.join([sys.executable, "-I", str(helper), token_path, repo.host, path])
        options = ("-c", "credential.helper=", "-c", "credential.helper=!" + command,
                   "-c", "credential.useHttpPath=true", "-c", "http.followRedirects=false")
        yield GitAccess(f"https://{repo.host}/{path}", options, _isolated_environment())


def _run_git(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    working(GIT_TIMEOUT + 10)
    result = subprocess.run(
        ["git", "--no-optional-locks", *args], cwd=cwd,
        env=env if env is not None else git_environment(LC_ALL="C"), capture_output=True,
        timeout=GIT_TIMEOUT, check=True,
    )
    return result.stdout.decode(errors="replace").rstrip("\n")


def git(*args: str, cwd: Path | None = None, failure: str) -> str:
    try:
        return _run_git(*args, cwd=cwd)
    except subprocess.TimeoutExpired as exc:
        raise WorkspaceError(f"{failure} Git timed out.") from exc
    except subprocess.CalledProcessError as exc:
        # A transport error may contain credentials from a configured Git helper.
        raise WorkspaceError(failure) from exc


def _push_failure(stderr: bytes) -> str:
    error = stderr.lower()
    if b"invalid github git token file" in error:
        return "Check the GitHub Git token file. It is missing, unreadable or invalid."
    if any(part in error for part in (b"[rejected]", b"[remote rejected]", b"protected branch", b"gh013")):
        return "Git push rejected. Check branch rules and remote history."
    if any(part in error for part in (b"returned error: 403", b"write access", b"denied to ", b"repository not found")):
        return "Check repository access and Git write permissions."
    if any(part in error for part in (b"authentication failed", b"invalid username or token",
                                      b"could not read username", b"could not read password",
                                      b"returned error: 401", b"permission denied (publickey")):
        return "Git authentication failed. Check the service's Git credentials."
    return "Git push failed. Check Git write access and connectivity."


def remote_git(repo: Repository, settings: Settings | None, command: str, options: tuple[str, ...],
               *refs: str, cwd: Path | None = None, failure: str) -> str:
    with git_access(repo, settings) as access, ExitStack() as stack:
        if access.options and cwd is None:
            # Avoid discovering local config in the orchestrator's own checkout.
            cwd = Path(stack.enter_context(TemporaryDirectory()))
        try:
            return _run_git(*access.options, "-c", "core.hooksPath=/dev/null", command, *options,
                            "--", access.url, *refs, cwd=cwd, env=access.env)
        except subprocess.CalledProcessError as exc:
            raise WorkspaceError(access.failure(command, exc.stderr or b"", failure)) from None
        except subprocess.TimeoutExpired:
            raise WorkspaceError(access.failure(command, b"timed out", f"{failure} Git timed out.")) from None


def push_verified(bare: Path, repo: Repository, refspec: str, settings: Settings | None,
                  *, dry_run: bool = False,
                  lease: tuple[int, str] | None = None, delete: bool = False,
                  release_branch: bool = False) -> None:
    """Push from the trusted publication repository, never from a worker checkout."""
    options = ["--no-replace-objects", "-c", "core.hooksPath=/dev/null", "-c", "push.followTags=false"]
    options.extend(["push", "--recurse-submodules=no"])
    if (delete or release_branch) and lease is None:
        raise PushRejected("Task branch deletion requires an exact lease.")
    if lease is not None:
        task_id, expected = lease
        name = "release-task" if release_branch else "task"
        ref = f"refs/heads/ai/{name}-{task_id}"
        sha, _, target = refspec.partition(":")
        valid_source = not sha if delete else full_sha(sha) and len(sha) == len(expected) and sha != expected
        valid_lease = full_sha(expected)
        if release_branch and not delete:
            # An empty expected value makes this a create-only push.
            valid_lease = expected == ""
            valid_source = full_sha(sha)
        if (type(task_id) is not int or task_id <= 0 or target != ref or not valid_lease or not valid_source):
            raise PushRejected("Invalid task ref or revision.")
        options.extend(["--porcelain", f"--force-with-lease={ref}:{expected}"])
    if dry_run:
        options.append("--dry-run")
    with git_access(repo, settings, github_push=True) as access:
        _push(bare, access, options, refspec, lease)


def _push(bare: Path, access: GitAccess, options: list[str], refspec: str, lease: tuple[int, str] | None):
    try:
        _run_git(*access.options, *options, "--", access.url, refspec, cwd=bare, env=access.env)
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr or b""
        reason = access.failure("push", stderr, _push_failure(stderr))
        if lease:
            # Only Git's single-ref status or a definite authentication refusal
            # permits a retry. Remote diagnostic text alone cannot prove rejection.
            rejected = any(line.startswith(b"!\t") and re.search(rb"\[(remote )?rejected\]", line)
                           for line in (exc.stdout or b"").splitlines())
            if rejected:
                message = "Git push rejected. Check branch rules and remote history."
                raise PushRejected(access.failure("push", b"", message)) from None
            if (re.search(rb"(?im)^fatal: (authentication failed|could not read username|could not read password"
                          rb"|unable to access .*: The requested URL returned error: (401|403)$)", stderr)
                    or re.search(rb"(?im)^git@[^ ]+: permission denied \(publickey", stderr)):
                raise PushRejected(reason) from None
        raise WorkspaceError(reason) from None
    except subprocess.TimeoutExpired:
        raise WorkspaceError(access.failure("push", b"timed out", "Git push timed out.")) from None


def _lookup_failure(error: subprocess.CalledProcessError, transport: str, host: str) -> str:
    # Classify locally. Only fixed summaries and the exit code may leave this function.
    stderr = (error.stderr or b"").lower()
    if transport == "SSH":
        if b"host key verification failed" in stderr or b"remote host identification has changed" in stderr:
            return "SSH host key verification failed. Check the service's trusted host keys."
        if b"permission denied (publickey" in stderr:
            return "SSH authentication failed. Check the SSH identity used by the service."
    if transport == "HTTPS" and any(message in stderr for message in (
        b"authentication failed", b"could not read username", b"could not read password",
        b"invalid username or token", b"returned error: 401",
    )):
        return "HTTPS authentication failed. Check the service's Git credentials."
    if b"timed out" in stderr:
        return "The remote lookup timed out."
    if transport == "SSH" and host == "bitbucket.org" and any(message in stderr for message in (
        b"repository not found", b"repository access denied", b"repository does not exist",
        b"repository either does not exist", b"you may not have access to this repository",
    )):
        return "Check the project path and read access for the service's SSH identity."
    return f"Git exited with code {error.returncode}. The cause of the lookup failure could not be determined."


def lookup_branch(repo: Repository, target: str, settings: Settings | None = None) -> Branch:
    requested = "HEAD"
    if target:
        if not target.isprintable():
            raise WorkspaceError("The target branch contains a control character.")
        ref = f"refs/heads/{target}"
        git("check-ref-format", ref, failure=f"Invalid target branch '{target}'.")
        requested = ref
    with git_access(repo, settings) as access, TemporaryDirectory() as directory:
        transport = "HTTPS" if access.url.lower().startswith("https://") else "SSH"
        lookup = f"git ls-remote ({transport}) {access.url} {requested}"
        try:
            output = _run_git(*access.options, "ls-remote", "--symref", "--", access.url, requested,
                              cwd=Path(directory) if access.options else None, env=access.env)
        except subprocess.CalledProcessError as exc:
            reason = _lookup_failure(exc, transport, repo.host)
            if access.options:
                reason = access.failure("ls-remote", exc.stderr or b"", reason)
                raise WorkspaceError(f"{reason} Requested ref: {requested}.") from None
            raise WorkspaceError(f"{lookup}. {reason}") from None
        except subprocess.TimeoutExpired:
            raise WorkspaceError(f"{lookup}. The remote lookup timed out.") from None
        except OSError:
            raise WorkspaceError(f"{lookup}. Could not start Git.") from None
    refs = []
    for line in output.splitlines():
        value, _, name = line.partition("\t")
        if name == requested:
            refs.append(value)
    if not target:
        target = next((v.removeprefix("ref: refs/heads/") for v in refs
                       if v.startswith("ref: refs/heads/")), "")
        if not target:
            raise WorkspaceError(f"{lookup}. The remote did not advertise a default branch.")
    for value in refs:
        if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
            return Branch(target, value)
    if not refs:
        raise WorkspaceError(f"{lookup}. Branch '{target}' does not exist on the registered repository.")
    raise WorkspaceError(f"{lookup}. The remote did not advertise a commit for the requested ref.")
