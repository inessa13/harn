"""Shared Git commands for project checkouts and provider branch resolution."""

import os
import re
import subprocess
from pathlib import Path
from typing import NamedTuple

from .git_urls import Repository


class WorkspaceError(Exception):
    pass


class Branch(NamedTuple):
    name: str
    sha: str


def git_environment(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("HARN_")}
    return {**env, "GIT_TERMINAL_PROMPT": "0", **extra}


def _run_git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", "--no-optional-locks", *args], cwd=cwd,
        env=git_environment(LC_ALL="C"), capture_output=True,
        timeout=300, check=True,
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
    if host == "bitbucket.org" and any(message in stderr for message in (
        b"repository not found", b"repository access denied", b"repository does not exist",
        b"repository either does not exist", b"you may not have access to this repository",
    )):
        return "Check the project path and read access for the service's SSH identity."
    return f"Git exited with code {error.returncode}. The cause of the lookup failure could not be determined."


def lookup_branch(repo: Repository, target: str) -> Branch:
    requested = "HEAD"
    if target:
        if not target.isprintable():
            raise WorkspaceError("The target branch contains a control character.")
        ref = f"refs/heads/{target}"
        git("check-ref-format", ref, failure=f"Invalid target branch '{target}'.")
        requested = ref
    remote = repo.remote
    transport = "HTTPS" if remote.lower().startswith("https://") else "SSH"
    lookup = f"git ls-remote ({transport}) {remote} {requested}"
    try:
        output = _run_git("ls-remote", "--symref", "--", remote, requested)
    except subprocess.CalledProcessError as exc:
        raise WorkspaceError(f"{lookup}. {_lookup_failure(exc, transport, repo.host)}") from None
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
