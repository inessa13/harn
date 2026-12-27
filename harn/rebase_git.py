"""Replay a pair of pinned refs in storage separate from all task workspaces."""

import hashlib
import json
import os
import re
import shutil
import subprocess

from .git_transport import remote_git
from .interfaces import Blocked, full_sha


def directory(root, token):
    if not re.fullmatch("[0-9a-f]{32}", token):
        raise Blocked("Invalid rebase identifier.")
    folder = root.absolute() / ".rebases" / token
    if folder.resolve() != root.resolve() / ".rebases" / token:
        raise Blocked("Invalid rebase storage.")
    return folder


def cleanup(root, token):
    path = directory(root, token)
    if path.exists():
        shutil.rmtree(path)


def local(path, *args, check=True):
    env = {
        "PATH": os.defpath,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_EDITOR": "true",
        "GIT_COMMITTER_NAME": "harn",
        "GIT_COMMITTER_EMAIL": "harn@localhost",
        "LC_ALL": "C",
    }
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "--literal-pathspecs", *args],
        env=env,
        cwd=path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=300,
        check=False,
    )
    if not check:
        return result
    if result.returncode:
        raise Blocked("Could not validate the isolated Git checkout.")
    return result.stdout.decode().rstrip("\n")


def conflict(path):
    records = local(path, "ls-files", "--unmerged", "-z")
    if not records:
        raise Blocked("Replay failed or would drop a task commit. Review the branch.")
    entries = {}
    for record in records.rstrip("\0").split("\0"):
        meta, name = record.split("\t", 1)
        mode, sha, stage = meta.split()
        if mode not in ("100644", "100755") or not name.isprintable():
            raise Blocked("Conflict contains an unsupported file type or name.")
        entries.setdefault(name, {})[stage] = sha
    return {
        "commit": local(path, "rev-parse", "REBASE_HEAD"),
        "paths": entries,
        "digest": hashlib.sha256(local(path, "ls-files", "-s", "-z").encode()).hexdigest(),
    }


def apply_files(path, expected, files):
    if conflict(path) != expected or not isinstance(files, dict) or files.keys() != expected["paths"].keys():
        raise Blocked("Resolution does not match the pending conflict.")
    for name, content in files.items():
        target = path / name
        if (
            target.resolve() != target
            or not target.is_relative_to(path)
            or (target.exists() and not target.is_file())
        ):
            raise Blocked("Invalid conflict path.")
        if content is None and ("2" not in expected["paths"][name] or "3" not in expected["paths"][name]):
            target.unlink(missing_ok=True)
        elif (
            isinstance(content, str)
            and "\0" not in content
            and not re.search(r"^(<{7}|={7}|>{7})( |$)", content, re.MULTILINE)
        ):
            target.write_text(content)
        else:
            raise Blocked("Incomplete conflict resolution.")
    local(path, "add", "--", *files)
    if local(path, "ls-files", "-u") or local(path, "diff", "--cached", "--check", check=False).returncode:
        raise Blocked("Unresolved conflict or invalid changes.")


def replay(root, row, repo, solutions, *, source_sha=None, settings=None, release_only=False, checkout_only=False):
    """Reconstruct interrupted replay from immutable inputs and accepted resolutions."""
    head = row.head if source_sha is None else source_sha
    if not full_sha(head) or not full_sha(row.master):
        raise Blocked("Missing input revision.")
    parent = directory(root, row.token)
    parent.mkdir(parents=True, exist_ok=True)
    path = parent / "checkout"
    if path.exists():
        shutil.rmtree(path)
    path.mkdir()
    local(
        path,
        "init",
        "-b",
        "initial",
        "--template=",
        "--object-format=" + ("sha1" if len(head) == 40 else "sha256"),
    )
    if release_only:
        remote_git(repo, settings, "fetch", ("--no-tags", "--no-recurse-submodules"),
                   "refs/heads/master", cwd=path, failure="Could not fetch master for release preparation.")
        if local(path, "rev-parse", "FETCH_HEAD") != row.master:
            raise Blocked("Master changed before release preparation.")
        local(path, "checkout", "--detach", row.master)
        return row.master, None
    source = f"refs/heads/ai/task-{row.task_id}"
    remote_git(
        repo, settings, "fetch", ("--no-tags", "--no-recurse-submodules"),
        source + ":refs/heads/task",
        "refs/heads/master:refs/heads/master",
        cwd=path,
        failure="Could not fetch the registered task branch and master.",
    )
    if local(path, "rev-parse", "task", "master").splitlines() != [head, row.master]:
        raise Blocked("Remote branches changed. Open /details for a fresh preview.")
    if checkout_only:
        local(path, "checkout", "--detach", head)
        return head, None
    base = local(path, "merge-base", head, row.master)
    if base == row.master:
        if not local(path, "diff", "--name-only", row.master, head):
            raise Blocked("The task branch has no reviewable changes relative to master.")
        local(path, "checkout", "--detach", head)
        return head, None
    commits = f"{base}..{head}"
    count = local(path, "rev-list", "--count", commits)
    if count == "0" or local(path, "rev-list", "--merges", commits):
        raise Blocked("Expected a nonempty linear task history.")
    local(path, "checkout", "--detach", head)
    result = local(
        path, "rebase", "--merge", "--reapply-cherry-picks", "--empty=ask", "--onto", row.master, base, check=False
    )
    for saved in solutions:
        if result.returncode == 0:
            raise Blocked("Replay no longer matches the saved decisions.")
        apply_files(path, json.loads(saved.context), json.loads(saved.result)["files"])
        result = local(path, "rebase", "--continue", check=False)
    if result.returncode:
        return None, conflict(path)
    sha = local(path, "rev-parse", "HEAD")
    local(path, "merge-base", "--is-ancestor", row.master, sha)
    if (
        local(path, "status", "--porcelain")
        or local(path, "rev-list", "--count", f"{row.master}..{sha}") != count
        or not local(path, "diff", "--name-only", row.master, sha)
    ):
        raise Blocked("The replay lost commits, left changes or has no reviewable diff.")
    return sha, None


def prepare_context(root, token, context, files):
    parent = directory(root, token)
    path = parent / "checkout"
    if conflict(path) != context:
        raise Blocked("Saved conflict no longer matches the checkout.")
    inputs = parent / "inputs"
    if inputs.exists():
        shutil.rmtree(inputs)
    for name, data in files.items():
        target = inputs / "approval" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (parent / ".codex").mkdir(exist_ok=True)
    for name, stages in context["paths"].items():
        for stage, sha in stages.items():
            side = {"1": "base", "2": "upstream", "3": "task"}[stage]
            target = inputs / side / name
            target.parent.mkdir(parents=True, exist_ok=True)
            blob = local(path, "cat-file", "blob", sha, check=False)
            if blob.returncode or b"\0" in blob.stdout:
                raise Blocked("Cannot resolve a binary conflict.")
            target.write_bytes(blob.stdout)


def export(root, row, bare, *, parent=None):
    """Import only the tested commit graph. The authenticated repo has no working tree."""
    from .verification_checkout import prepare

    if not full_sha(row.candidate) or not full_sha(row.master):
        raise Blocked("Invalid candidate SHA.")
    path = directory(root, row.token) / "checkout"
    if path.resolve() != path or local(path, "rev-parse", "HEAD") != row.candidate:
        raise Blocked("The verified checkout changed.")
    scratch = bare.parent / "export"
    scratch.mkdir()
    pack = bare.parent / "candidate.pack"
    prepare(path, scratch, row.candidate, export=pack)
    bare.mkdir()
    local(
        bare,
        "init",
        "--bare",
        "--template=",
        "--object-format=" + ("sha1" if len(row.candidate) == 40 else "sha256"),
    )
    with pack.open("rb") as stream:
        subprocess.run(
            ["git", "index-pack", "--stdin", "--strict"],
            cwd=bare,
            stdin=stream,
            env={
                "PATH": os.defpath,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_ALLOW_PROTOCOL": "",
                "GIT_NO_REPLACE_OBJECTS": "1",
            },
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=300,
            check=True,
        )
    if parent:
        if local(bare, "rev-list", "--parents", "-1", row.candidate) != f"{row.candidate} {parent}":
            raise Blocked("Repair must be a direct child of the verified head.")
    else:
        local(bare, "merge-base", "--is-ancestor", row.master, row.candidate)
