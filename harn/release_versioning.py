"""Trusted repository policies and isolated task-release version preparation."""

import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

from .git_transport import WorkspaceError, git_access, remote_git
from .git_urls import Repository
from .interfaces import Blocked, full_sha
from .rebase_git import local
from .versions import next_versions, stable_version


@dataclass(frozen=True)
class Version:
    version: str
    tag: str | None = None


class Policy(Protocol):
    files: tuple[str, ...]

    def plan(self, path: Path, base: str, evidence: str) -> Version: ...
    def merged(self, path: Path, base: str, merge: str) -> Version | None: ...
    def apply(self, path: Path, version: Version) -> None: ...
    def validate(self, path: Path, previous: str, version: Version) -> None: ...


def harn_metadata(project, lock):
    version = project["project"]["version"]
    entries = [package for package in lock["package"]
               if package["name"] == "harn" and package.get("source", {}).get("virtual") == "."]
    if (project["project"]["name"] != "harn" or stable_version(version) is None
            or len(entries) != 1 or entries[0].get("version") != version):
        raise ValueError
    return version, project, lock, entries[0]


class HarnPolicy:
    files = ("pyproject.toml", "uv.lock")

    def metadata(self, path, revision=None):
        def read(name):
            if revision:
                if not local(path, "ls-tree", revision, "--", name).startswith(("100644 ", "100755 ")):
                    raise ValueError
                return local(path, "show", f"{revision}:{name}")
            return (path / name).read_text()

        project = tomllib.loads(read("pyproject.toml"))
        lock = tomllib.loads(read("uv.lock"))
        return harn_metadata(project, lock)

    def plan(self, path, base, evidence):
        patch, minor = next_versions(self.metadata(path, base)[0])
        lines = [line.strip(" -*\t") for line in evidence.splitlines() if line.strip()]
        maintenance = lines and all(re.match(r"(?:fix|chore|docs|test|refactor|ci|build|style)(?:\([\w.-]+\))?:\s+\S", line, re.I)
                                    for line in lines)
        mixed = re.search(r"\b(?:breaking|features?|feat)\b", evidence, re.I)
        version = patch if maintenance and not mixed else minor
        return Version(version, f"v{version}")

    def merged(self, path, base, merge):
        previous, version = self.metadata(path, base)[0], self.metadata(path, merge)[0]
        if previous == version:
            return None
        if version not in next_versions(previous):
            raise Blocked("The proven merge does not contain a supported harn version advance.")
        return Version(version, f"v{version}")

    def apply(self, path, version):
        if self.metadata(path)[0] == version.version:
            return
        project = path / "pyproject.toml"
        text = project.read_text()
        section = re.search(r"(?ms)^\[project\][^\n]*\n.*?(?=^\[|\Z)", text)
        if not section:
            raise ValueError
        updated, count = re.subn(r'(?m)^(\s*version\s*=\s*)([\'"])\d+\.\d+\.\d+\2',
                                 lambda match: f'{match[1]}"{version.version}"', section[0])
        if count != 1:
            raise ValueError
        project.write_text(text[:section.start()] + updated + text[section.end():])
        with TemporaryDirectory(prefix="harn-version-tool-") as directory:
            subprocess.run([shutil.which("uv") or "uv", "--no-config", "--no-python-downloads", "lock",
                            "--offline", "--no-build", "--python", sys.executable], cwd=path, check=True, timeout=60,
                           env={"PATH": os.defpath, "HOME": directory, "UV_CACHE_DIR": directory},
                           stdin=subprocess.DEVNULL, capture_output=True)

    def validate(self, path, previous, version):
        _, old_project, old_lock, old_entry = self.metadata(path, previous)
        actual, project, lock, entry = self.metadata(path)
        if actual != version.version:
            raise ValueError
        project["project"]["version"] = old_project["project"]["version"]
        entry["version"] = old_entry["version"]
        if project != old_project or lock != old_lock:
            raise ValueError


HARN = Repository.parse("https://github.com/inessa13/harn")
DEFAULTS = {HARN: "harn-v1"}
POLICIES = {HARN: {"harn-v1": HarnPolicy()}}


def resolve(repo, entry):
    policy = entry.get("release_versioning", DEFAULTS.get(repo))
    if ((repo in DEFAULTS or "release_versioning" in entry)
            and (not isinstance(policy, str) or policy not in POLICIES.get(repo, {})
                 or (repo == HARN and policy != DEFAULTS[HARN]))):
        raise Blocked("Invalid release versioning policy for the registered repository.")
    return policy


def handler(repo, policy) -> Policy:
    try:
        return POLICIES[repo][policy]
    except KeyError:
        raise Blocked("The release versioning policy changed. Review a fresh release plan.") from None


def read_plan(repo, policy, master, evidence, *, merge=None, parent=None, settings=None):
    if not all(full_sha(sha) for sha in (master, merge, parent) if sha is not None):
        raise Blocked("Invalid release version inputs.")
    backend = handler(repo, policy)
    try:
        with TemporaryDirectory(prefix="harn-version-plan-") as directory:
            path = Path(directory)
            local(path, "init", "--bare", "--template=", "--object-format=" + ("sha1" if len(master) == 40 else "sha256"))
            depth = () if merge else ("--depth=1",)
            remote_git(repo, settings, "fetch", (*depth, "--no-tags", "--no-recurse-submodules"),
                       "refs/heads/master", cwd=path, failure="Could not read master for version planning.")
            if local(path, "rev-parse", "FETCH_HEAD") != master:
                raise Blocked("Master changed while planning the release version. Review a fresh preview.")
            result = backend.merged(path, parent, merge) if merge else backend.plan(path, master, evidence)
            if result is None and merge:
                return None
            if (not isinstance(result, Version) or not isinstance(result.version, str) or not result.version.strip()
                    or any(not character.isprintable() for character in result.version)
                    or (result.tag is not None and (not isinstance(result.tag, str) or not result.tag
                        or local(path, "check-ref-format", f"refs/tags/{result.tag}", check=False).returncode))):
                raise ValueError
            return {"policy": policy, **asdict(result)}
    except WorkspaceError as exc:
        raise Blocked(str(exc)) from None
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
        raise Blocked("Could not plan a valid release version from the registered repository.") from None


def prepare(path, repo, plan, candidate):
    backend = handler(repo, plan["policy"])
    version = Version(plan["version"], plan["tag"])
    try:
        if local(path, "rev-parse", "HEAD") != candidate or local(path, "status", "--porcelain"):
            raise ValueError
        for name in backend.files:
            file = path / name
            if file.resolve() != file.absolute() or not file.is_file():
                raise ValueError
        backend.apply(path, version)
        backend.validate(path, candidate, version)
        changed = set(local(path, "diff", "--name-only", "-z", candidate).split("\0")) - {""}
        if (changed - set(backend.files) or local(path, "ls-files", "--others")
                or local(path, "rev-parse", "HEAD") != candidate):
            raise ValueError
        if not changed:
            return candidate
        local(path, "add", "--", *backend.files)
        local(path, "-c", "user.name=harn", "-c", "user.email=harn@localhost", "commit", "-m",
              f"Prepare release {version.version}")
        return local(path, "rev-parse", "HEAD")
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
        raise Blocked("The release versioning handler could not produce valid, scoped version changes.") from None


def tag_target(repo, tag, settings=None):
    ref = f"refs/tags/{tag}"
    peeled = f"{ref}^{{}}"
    with git_access(repo, settings) as access, TemporaryDirectory() as directory:
        result = subprocess.run(["git", *access.options, "ls-remote", "--exit-code", "--", access.url, ref, peeled],
                                env=access.env, cwd=directory if access.options else None, timeout=10,
                                text=True, errors="replace", capture_output=True, check=False)
    if result.returncode == 2 and not result.stdout:
        return None
    refs = {}
    if not result.returncode:
        for line in result.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) != 2 or not full_sha(parts[0]) or parts[1] not in (ref, peeled) or parts[1] in refs:
                break
            refs[parts[1]] = parts[0]
        else:
            if ref in refs:
                return refs.get(peeled, refs[ref])
    reason = access.failure("ls-remote", result.stderr.encode(), "Cannot verify the exact release tag through Git.")
    raise WorkspaceError(reason)
