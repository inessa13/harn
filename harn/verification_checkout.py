"""Standalone offline helper. Read only objects reachable from the requested commit."""

import os
import re
import subprocess
import sys
from pathlib import Path


def prepare(source: Path, target: Path, sha: str, *, export: Path | None = None) -> None:
    objects = source / ".git/objects"
    if (not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha)
            or objects.resolve(strict=True) != objects or any(target.iterdir())
            or (objects / "info/alternates").exists()):
        raise ValueError("Expected an independent object store, full SHA and empty destination.")
    env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_ALLOW_PROTOCOL": "", "GIT_NO_REPLACE_OBJECTS": "1"}

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=target, env=env, stdin=subprocess.DEVNULL)

    git("init", "--template=", "--object-format=" + ("sha256" if len(sha) == 64 else "sha1"))
    if export is not None:
        with export.open("wb") as output:
            subprocess.run(["git", "pack-objects", "--revs", "--stdout"], cwd=target,
                           env={**env, "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects)},
                           input=(sha + "\n").encode(), stdout=output, timeout=300, check=True)
        return
    # Run both programs in the new repository. Only the pack producer can see
    # the source objects. No inherited refs, hooks, config or persistent alternates.
    with subprocess.Popen(["git", "pack-objects", "--revs", "--stdout"], cwd=target,
                          env={**env, "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects)},
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as pack:
        pack.stdin.write((sha + "\n").encode())
        pack.stdin.close()
        try:
            subprocess.run(["git", "index-pack", "--stdin", "--strict"], cwd=target,
                           env=env, stdin=pack.stdout, check=True)
        finally:
            pack.stdout.close()
        if pack.wait():
            raise ValueError("Cannot export the requested commit.")
    git("checkout", "--detach", sha)
    if git("rev-parse", "HEAD").decode().strip() != sha or git("status", "--porcelain", "--ignored"):
        raise ValueError("Checkout does not match the saved commit.")


if __name__ == "__main__":
    if sys.argv[2:] == ["export"]:
        target = Path("/tmp/objects")
        target.mkdir()
        prepare(Path("/source"), target, sys.argv[1], export=Path("/output"))
    else:
        prepare(Path("/source"), Path("/checkout"), sys.argv[1])
