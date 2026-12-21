"""Standalone Git inspection program run by Python in the offline worker."""

import json
import os
import subprocess
import sys
from pathlib import Path


def inspect_checkout(path: Path, branch: str, base: str) -> dict:
    def git(*args):
        return subprocess.check_output(
            ["git", "--no-optional-locks", "--no-replace-objects", "-c", "core.fsmonitor=false",
             "-c", "core.hooksPath=/dev/null", "-c", "core.commitGraph=false", *args],
            cwd=path, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
            env={"PATH": os.defpath, "HOME": "/tmp", "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_ALLOW_PROTOCOL": "", "GIT_GRAFT_FILE": "/dev/null"},
        ).decode().rstrip("\n")

    metadata = path / ".git"
    if path.is_symlink() or not metadata.is_dir() or metadata.is_symlink() or (metadata / "commondir").exists():
        return {"error": "Expected an independent checkout."}
    try:
        if git("rev-parse", "--show-toplevel") != str(path.resolve()):
            return {"error": "Unexpected work tree."}
        origin = git("config", "--get-all", "remote.origin.url")
        if (git("remote", "get-url", "--all", "origin") != origin
                or git("remote", "get-url", "--push", "--all", "origin") != origin):
            return {"error": "Unexpected origin rewrite or push URL."}
        if git("symbolic-ref", "-q", "HEAD") != f"refs/heads/{branch}":
            return {"error": "Unexpected task branch."}
        head = git("rev-parse", "--verify", "HEAD^{commit}")
        try:
            git("merge-base", "--is-ancestor", base, head)
        except subprocess.CalledProcessError:
            return {"error": "HEAD does not descend from the saved base."}
        # A worker can mask changes with assume-unchanged or skip-worktree flags.
        if any(entry and (entry[0].islower() or entry[0] == "S")
               for entry in git("ls-files", "-v").splitlines()):
            return {"error": "Index flags hide working tree changes."}
        if git("status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"):
            return {"error": "Uncommitted changes remain."}
        return {"origin": origin, "sha": head}
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return {"error": "Cannot inspect the checkout. Check origin, branch and Git metadata."}


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[3] == "publication":
        print(json.dumps(inspect_checkout(Path("/source"), sys.argv[1], sys.argv[2])))
        sys.exit()
    branch, bases = sys.argv[1:]
    print(json.dumps({alias: inspect_checkout(Path("repos") / alias, branch, sha)
                      for alias, sha in json.loads(bases).items()}))
