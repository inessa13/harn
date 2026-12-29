"""Trusted repository policies and isolated task-release version preparation."""

import ast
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
    previous: str | None = None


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


class StablePolicy:
    completion = "staging"

    def release_version(self, previous, version):
        return Version(version, f"v{version}", previous if self.completion == "tag" else None)

    def plan(self, path, base, evidence):
        previous = self.metadata(path, base)[0]
        patch, minor = next_versions(previous)
        lines = [line.strip(" -*\t") for line in evidence.splitlines() if line.strip()]
        maintenance = lines and all(re.match(r"(?:fix|chore|docs|test|refactor|ci|build|style)(?:\([\w.-]+\))?:\s+\S", line, re.I)
                                    for line in lines)
        mixed = re.search(r"\b(?:breaking|features?|feat)\b", evidence, re.I)
        version = patch if maintenance and not mixed else minor
        return self.release_version(previous, version)

    def merged(self, path, base, merge):
        previous, version = self.metadata(path, base)[0], self.metadata(path, merge)[0]
        if previous == version and self.completion == "staging":
            return None
        if version not in next_versions(previous):
            raise Blocked("The proven merge does not contain a supported release version advance.")
        return self.release_version(previous, version)


class HarnPolicy(StablePolicy):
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


def runtime_version(text):
    tree = ast.parse(text)
    writes = [node for node in ast.walk(tree) if isinstance(node, ast.Name)
              and node.id == "__version__" and not isinstance(node.ctx, ast.Load)]
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(writes) == 1 and node.targets == writes
                and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            return node.value.value
    raise ValueError


def replace_version(text, field, previous, version):
    pattern = rf"""(?m)^[ \t]*{field}[ \t]*=[ \t]*(['"])({re.escape(previous)})\1[ \t]*(?:#.*)?\r?$"""
    match, = re.finditer(pattern, text)
    return text[:match.start(2)] + version + text[match.end(2):]


class PythonPackagePolicy(StablePolicy):
    package: str
    source: dict
    files: tuple[str, ...]
    require_ci = True

    def release_version(self, previous, version):
        return Version(version, f"v{version}", previous)

    def metadata(self, path, revision=None):
        def read(name):
            if not revision:
                return (path / name).read_bytes().decode()
            if not local(path, "ls-tree", revision, "--", name).startswith(("100644 ", "100755 ")):
                raise ValueError
            result = local(path, "show", f"{revision}:{name}", check=False)
            result.check_returncode()
            return result.stdout.decode()

        texts = tuple(map(read, self.files))
        project = tomllib.loads(texts[0])["project"]
        packages = tomllib.loads(texts[1])["package"]
        index, = (i for i, pkg in enumerate(packages)
                  if pkg["name"] == self.package and pkg["source"] == self.source)
        version = project["version"]
        if (project["name"] != self.package or stable_version(version) is None
                or packages[index]["version"] != version or runtime_version(texts[2]) != version):
            raise ValueError
        return version, texts, index

    def updated(self, metadata, version):
        current, texts, index = metadata
        if (not stable_version(version.previous) or version.version not in next_versions(version.previous) or version.tag != f"v{version.version}"
                or current not in (version.previous, version.version)):
            raise Blocked(f"The {self.package} version {current} conflicts with the planned bump to {version.version}.")
        if current == version.version:
            return texts
        project, lock, runtime = texts
        section = re.search(r"(?ms)^\[project\][^\n]*\n.*?(?=^\[|\Z)", project)
        if not section:
            raise ValueError
        project = (project[:section.start()] + replace_version(section[0], "version", current, version.version)
                   + project[section.end():])
        parts = re.split(r"(?m)(?=^\[\[package\]\])", lock)
        parts[index + 1] = replace_version(parts[index + 1], "version", current, version.version)
        return project, "".join(parts), replace_version(runtime, "__version__", current, version.version)

    def apply(self, path, version):
        metadata = self.metadata(path)
        updated = self.updated(metadata, version)
        if updated != metadata[1]:
            for name, text in zip(self.files, updated, strict=True):
                (path / name).write_bytes(text.encode())

    def validate(self, path, previous, version):
        expected = self.updated(self.metadata(path, previous), version)
        actual, texts, _ = self.metadata(path)
        if actual != version.version or texts != expected or local(path, "diff", "--summary", previous):
            raise ValueError


class DavoToolsPolicy(PythonPackagePolicy):
    completion = "tag"
    package = "davo-tools"
    source = {"editable": "."}
    files = ("pyproject.toml", "uv.lock", "davo/version.py")


class PersonalSitePolicy(PythonPackagePolicy):
    package = "personal-site"
    source = {"virtual": "."}
    files = ("pyproject.toml", "uv.lock", "web/__init__.py")


class Ws2Policy(PythonPackagePolicy):
    package = "ws"
    source = {"virtual": "."}
    files = ("pyproject.toml", "uv.lock", "ws/__init__.py")


class ProxyPolicy(StablePolicy):
    files = ("VERSION",)
    require_ci = True

    def release_version(self, previous, version):
        return Version(version, f"v{version}", previous)

    def metadata(self, path, revision=None):
        if revision:
            if not local(path, "ls-tree", revision, "--", "VERSION").startswith("100644 blob "):
                raise ValueError
            result = local(path, "show", f"{revision}:VERSION", check=False)
            result.check_returncode()
            raw = result.stdout
        else:
            file = path / "VERSION"
            if file.is_symlink() or not file.is_file() or file.stat().st_mode & 0o111:
                raise ValueError
            raw = file.read_bytes()
        version = raw.decode("ascii").removesuffix("\n")
        if not stable_version(version):
            raise ValueError
        return version, raw

    def updated(self, metadata, version):
        current, raw = metadata
        if (not stable_version(version.previous) or version.version not in next_versions(version.previous)
                or version.tag != f"v{version.version}" or current not in (version.previous, version.version)):
            raise Blocked("VERSION conflicts with the planned reverse-proxy release.")
        return version.version.encode() + raw[len(current):]

    def apply(self, path, version):
        metadata = self.metadata(path)
        updated = self.updated(metadata, version)
        if metadata[1] != updated:
            (path / "VERSION").write_bytes(updated)

    def validate(self, path, previous, version):
        expected = self.updated(self.metadata(path, previous), version)
        if (self.metadata(path)[1] != expected or local(path, "diff", "--summary", previous)
                or local(path, "diff", "--name-only", previous) not in ("", "VERSION")):
            raise ValueError


PROXY = Repository.parse("https://bitbucket.org/davo/reverse-proxy")
PROXY_POLICY = "reverse-proxy-v1"
SITE_POLICY = "personal-site-v1"
WS2_POLICY = "ws2-v1"
BITBUCKET_POLICIES = (SITE_POLICY, WS2_POLICY, PROXY_POLICY)
WS2 = Repository.parse("https://bitbucket.org/davo/ws2")
WS2_ENVIRONMENTS = ("public-site", "ru1")
PERSONAL_SITE = Repository.parse("https://bitbucket.org/davo/personal_site")
DAVO_TOOLS = Repository.parse("https://github.com/inessa13/davo-tools")
HARN = Repository.parse("https://github.com/inessa13/harn")
DEFAULTS = {HARN: "harn-v1"}
POLICIES = {
    PROXY: {PROXY_POLICY: ProxyPolicy()},
    HARN: {"harn-v1": HarnPolicy()},
    DAVO_TOOLS: {"davo-tools-v1": DavoToolsPolicy()},
    WS2: {WS2_POLICY: Ws2Policy()},
    PERSONAL_SITE: {SITE_POLICY: PersonalSitePolicy()},
}


def check_proxy(alias, repo, entry):
    if repo == PROXY or entry.get("release_versioning") == PROXY_POLICY:
        if alias != "reverse-proxy" or resolve(repo, entry) != PROXY_POLICY:
            raise Blocked("Restore the reverse-proxy catalog identity and release policy.")


def resolve(repo, entry):
    policy = entry.get("release_versioning", DEFAULTS.get(repo))
    if repo == PROXY and (policy != PROXY_POLICY or entry.get("target_branch") != "master"):
        raise Blocked("Configure reverse-proxy-v1 on reverse-proxy targeting master.")
    if ((repo in DEFAULTS or "release_versioning" in entry)
            and (not isinstance(policy, str) or policy not in POLICIES.get(repo, {})
                 or (repo == HARN and policy != DEFAULTS[HARN]))):
        raise Blocked("Invalid release versioning policy for the registered repository.")
    if (policy == WS2_POLICY or "release_environments" in entry) and (
            policy != WS2_POLICY or entry.get("release_environments") != list(WS2_ENVIRONMENTS)):
        raise Blocked("Invalid release environments for the registered repository.")
    return policy


def environments(repo, entry):
    resolve(repo, entry)
    return tuple(entry.get("release_environments", ("staging",)))


def handler(repo, policy) -> Policy:
    try:
        return POLICIES[repo][policy]
    except KeyError:
        raise Blocked("The release versioning policy changed. Review a fresh release plan.") from None


def tag_url(repository, tag):
    repo = Repository.parse(repository)
    path = "src" if repo.host == "bitbucket.org" else "tree"
    return f"https://{repo.host}/{repo.path}/{path}/{tag}"


def tag_completion(plan):
    return (plan or {}).get("completion", "staging") == "tag"


def requires_ci(repo, plan):
    return bool(plan and getattr(POLICIES.get(repo, {}).get(plan["policy"]), "require_ci", False))


def validate_completion(repo, plan):
    if not plan:
        return
    backend = POLICIES.get(repo, {}).get(plan["policy"])
    mode = plan.get("completion", "staging")
    if mode not in ("staging", "tag") or mode != getattr(backend, "completion", "staging"):
        raise Blocked("Invalid release completion policy. Review the release plan.")
    if (tag_completion(plan) or plan["policy"] in BITBUCKET_POLICIES) and (
            not backend or not stable_version(plan.get("previous"))
            or plan.get("version") not in next_versions(plan["previous"])
            or plan.get("tag") != f"v{plan['version']}"):
        raise Blocked("Invalid release version or expected tag. Review the release plan.")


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
            if merge and policy in BITBUCKET_POLICIES and result:
                expected = backend.plan(path, parent, evidence)
                if expected != result:
                    raise Blocked(f"Merged version {result.version} differs from expected {expected.version}.")
            if result is None and merge:
                return None
            if (not isinstance(result, Version) or not isinstance(result.version, str) or not result.version.strip()
                    or any(not character.isprintable() for character in result.version)
                    or (result.tag is not None and (not isinstance(result.tag, str) or not result.tag
                        or local(path, "check-ref-format", f"refs/tags/{result.tag}", check=False).returncode))):
                raise ValueError
            plan = {"policy": policy, **asdict(result)}
            if result.previous is None:
                del plan["previous"]
            if getattr(backend, "completion", "staging") == "tag":
                plan["completion"] = "tag"
            return plan
    except WorkspaceError as exc:
        raise Blocked(str(exc)) from None
    except (KeyError, IndexError, SyntaxError, ValueError, TypeError, OSError, subprocess.SubprocessError):
        raise Blocked("Could not plan a valid release version from the registered repository.") from None


def prepare(path, repo, plan, candidate):
    backend = handler(repo, plan["policy"])
    version = Version(plan["version"], plan["tag"], plan.get("previous"))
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
    except (KeyError, IndexError, SyntaxError, ValueError, TypeError, OSError, subprocess.SubprocessError):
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
