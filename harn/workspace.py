"""Create and verify the persistent files handed to specification drafting."""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .git_urls import git_remote_url
from .storage import ProjectBase


class WorkspaceError(Exception):
    pass


def repository_identity(url: str) -> tuple[str, str]:
    # Accept the provider's page URL or its credential-free SSH clone address.
    match = re.fullmatch(
        r"(https://|ssh://git@|git@)(github\.com|bitbucket\.org|ssh\.bitbucket\.org)([/:])"
        r"([\w.-]+/[\w.-]+)/?", url, flags=re.ASCII | re.IGNORECASE,
    )
    if match:
        prefix, host, separator, path = match.groups()
        host = host.lower()
        if host == "ssh.bitbucket.org" and prefix.lower() != "https://":
            host = "bitbucket.org"
        owner, repo = path.removesuffix(".git").split("/")
        if host in {"github.com", "bitbucket.org"} and separator == (":" if prefix == "git@" else "/") and all(
            part not in {"", ".", ".."} for part in (owner, repo)
        ):
            return host, f"{owner}/{repo}".lower()
    raise WorkspaceError("Use a credential-free GitHub.com or Bitbucket Cloud repository URL.")


def _run_git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", "--no-optional-locks", *args], cwd=cwd,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}, capture_output=True,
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


def resolve_branch(url: str, target: str) -> tuple[str, str]:
    requested = "HEAD"
    if target:
        if not target.isprintable():
            raise WorkspaceError("The target branch contains a control character.")
        ref = f"refs/heads/{target}"
        git("check-ref-format", ref, failure=f"Invalid target branch '{target}'.")
        requested = ref
    remote = git_remote_url(url)
    host, _ = repository_identity(remote)
    transport = "HTTPS" if remote.lower().startswith("https://") else "SSH"
    lookup = f"git ls-remote ({transport}) {remote} {requested}"
    try:
        output = _run_git("ls-remote", "--symref", "--", remote, requested)
    except subprocess.CalledProcessError as exc:
        raise WorkspaceError(f"{lookup}. {_lookup_failure(exc, transport, host)}") from None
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
            return target, value
    if not refs:
        raise WorkspaceError(f"{lookup}. Branch '{target}' does not exist on the registered repository.")
    raise WorkspaceError(f"{lookup}. The remote did not advertise a commit for the requested ref.")


def directory(path: Path) -> Path:
    if path.is_symlink():
        raise WorkspaceError(f"Expected a directory at {path}, found a symbolic link.")
    path.mkdir(exist_ok=True)
    return path


def task_directory(workspace_root: Path, task_id: int) -> Path:
    workspace_root.mkdir(parents=True, exist_ok=True)
    root = directory(workspace_root / str(task_id))
    directory(root / "repos")
    staging = directory(root / ".harn-staging")
    owner = staging / ".harn-owned"
    if not owner.exists():
        if any(staging.iterdir()):
            raise WorkspaceError(f"Unexpected files in the staging directory at {staging}.")
        owner.touch(exist_ok=False)
    if owner.is_symlink() or not owner.is_file():
        raise WorkspaceError(f"Unexpected staging marker at {owner}.")
    return root


def checkout_path(root: Path, alias: str) -> Path:
    if (not alias or alias in {".", ".."} or "/" in alias or "\\" in alias
            or "\0" in alias or not alias.isprintable()):
        raise WorkspaceError("The repository alias must be a single directory name.")
    parent = directory(root / "repos")
    path = parent / alias
    if path.is_symlink():
        raise WorkspaceError(f"Expected a checkout at {path}, found a symbolic link.")
    return path


def verify_origin(path: Path, base: ProjectBase) -> None:
    if path.is_symlink() or not (path / ".git").is_dir() or (path / ".git").is_symlink():
        raise WorkspaceError(f"Expected an independent Git checkout at {path}.")
    reason = f"Cannot inspect the checkout at {path}."
    if Path(git("rev-parse", "--show-toplevel", cwd=path, failure=reason)) != path.resolve():
        raise WorkspaceError(f"Git is using a different work tree at {path}.")
    origin = git("config", "--get-all", "remote.origin.url", cwd=path, failure=reason)
    if repository_identity(origin) != repository_identity(base.url):
        raise WorkspaceError(f"Checkout at {path} has a different origin.")


def verify_checkout(path: Path, base: ProjectBase, branch: str) -> None:
    verify_origin(path, base)
    reason = f"Cannot inspect the checkout at {path}."
    if git("symbolic-ref", "-q", "HEAD", cwd=path, failure=f"Detached HEAD at {path}.") != f"refs/heads/{branch}":
        raise WorkspaceError(f"Expected local branch {branch} at {path}.")
    if git("rev-parse", "HEAD", cwd=path, failure=reason) != base.sha:
        raise WorkspaceError(f"Expected saved commit {base.sha} at {path}.")
    if git("status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none",
           cwd=path, failure=reason):
        raise WorkspaceError(f"Checkout at {path} has local changes.")


def prepare_checkout(root: Path, alias: str, base: ProjectBase, branch: str) -> None:
    path = checkout_path(root, alias)
    if path.exists():
        verify_checkout(path, base, branch)
        return

    # The single worker owns this scratch path. A hard stop can leave a partial clone.
    staging = directory(root / ".harn-staging")
    clone = directory(staging / "repos") / alias
    checkout_error = f"Could not check out saved commit {base.sha}."
    if clone.is_symlink():
        raise WorkspaceError(f"Unexpected symbolic link at {clone}.")
    if clone.exists():
        try:
            # A completed transfer can still contain the only copy of the saved SHA.
            verify_origin(clone, base)
            git("checkout", "-B", branch, base.sha, cwd=clone, failure=checkout_error)
            verify_checkout(clone, base, branch)
        except WorkspaceError:
            shutil.rmtree(clone)
    if not clone.exists():
        reason = f"Could not clone the repository for saved commit {base.sha}. Check repository read access."
        url = git_remote_url(base.url)
        git("clone", "--no-checkout", "--origin", "origin", "--", url, str(clone), failure=reason)
        try:
            git("cat-file", "-e", f"{base.sha}^{{commit}}", cwd=clone, failure="Object absent.")
        except WorkspaceError:
            git("fetch", "--no-tags", "--", url, base.sha, cwd=clone,
                failure=f"Could not fetch saved commit {base.sha}. Restore it on the remote and retry.")
        git("checkout", "-B", branch, base.sha, cwd=clone, failure=checkout_error)
    verify_checkout(clone, base, branch)
    if path.exists() or path.is_symlink():
        raise WorkspaceError(f"A checkout appeared at {path} during preparation.")
    clone.rename(path)


def scaffold_file(path: Path, contents: str, scratch: Path) -> None:
    if not path.exists() and not path.is_symlink():
        with tempfile.NamedTemporaryFile(dir=scratch) as temp:
            temp.write(contents.encode())
            temp.flush()
            os.link(temp.name, path)
    if path.is_symlink() or not path.is_file() or path.read_bytes() != contents.encode():
        raise WorkspaceError(f"Conflicting OpenSpec scaffold at {path}.")


def ensure_scaffold(root: Path, task_id: int) -> None:
    directory(root / ".codex")
    spec = directory(root / "openspec")
    changes = directory(spec / "changes")
    name = f"task-{task_id}"
    for entry in changes.iterdir():
        if entry.name not in {name, "archive"} and entry.is_dir():
            raise WorkspaceError(f"Unexpected OpenSpec change at {entry}.")
    change = directory(changes / name)
    scratch = directory(root / ".harn-staging")
    scaffold_file(spec / "config.yaml", "schema: spec-driven\n", scratch)
    scaffold_file(change / ".openspec.yaml", "schema: spec-driven\n", scratch)
