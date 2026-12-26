import fcntl
import hashlib
import logging
import subprocess
import tomllib
from pathlib import Path

from .config import Settings
from .git_transport import GitAccess, git_access, git_environment
from .git_urls import Repository, credential_free_url
from .verification_profiles import snapshot


log = logging.getLogger(__name__)
LAST_GOOD = "refs/harn/last-good"


class CatalogUnavailable(Exception):
    pass


def _git(repo: Path, command: str, *args: str, access: GitAccess | None = None) -> bytes:
    try:
        result = subprocess.run(
            ["git", "--git-dir", str(repo), *(access.options if access else ()), command, *args],
            env=access.env if access else git_environment(),
            check=True, timeout=60, capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        # Git diagnostics and arguments can include credentials from transport URLs.
        reason = f"git {command} failed with exit code {exc.returncode}"
        raise ValueError(access.failure(command, exc.stderr, reason) if access else reason) from None
    except subprocess.TimeoutExpired:
        reason = f"git {command} timed out"
        raise ValueError(access.failure(command, b"timed out", reason) if access else reason) from None
    return result.stdout


def _read_projects(repo: Path, revision: str) -> dict[str, dict]:
    contents = _git(repo, "show", f"{revision}:projects.toml")
    projects = tomllib.loads(contents.decode("utf-8")).get("projects")
    if not isinstance(projects, dict) or not all(isinstance(v, dict) for v in projects.values()):
        raise ValueError("Invalid [projects] table")

    def read(path):
        if not _git(repo, "ls-tree", revision, "--", path).startswith((b"100644 ", b"100755 ")):
            raise ValueError("Missing regular verification profile file")
        return _git(repo, "show", f"{revision}:{path}").decode()

    sha = None
    for alias, entry in projects.items():
        entry.pop("_verification_profile", None)
        image = entry.get("verification_image")
        if isinstance(image, str) and image.strip().startswith("build://"):
            sha = sha or _git(repo, "rev-parse", "--verify", revision + "^{commit}").decode().strip()
            try:
                entry["_verification_profile"] = snapshot(alias, image.strip(), sha, read)
            except ValueError:
                log.warning("Invalid verification profile for %s", alias)
    return projects


def load_catalog(settings: Settings, *, fresh=False) -> dict[str, dict]:
    """Fetch the selected branch and retain the newest readable catalog across restarts."""
    url = str(settings.meta_repo_url)
    branch = settings.meta_repo_branch.strip()
    ref = f"refs/heads/{branch}" if branch else "HEAD"
    key = hashlib.sha256(f"{url}\0{ref}".encode()).hexdigest()
    directory = settings.database_path.parent / "catalog" / key
    repo = directory / "meta.git"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "refresh.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if not (repo / "HEAD").exists():
                    _git(repo, "init", "--bare")
                if branch:
                    _git(repo, "check-ref-format", ref)
                with git_access(Repository.parse(url), settings) as access:
                    _git(repo, "fetch", "--depth=1", "--no-tags", "--no-recurse-submodules", "--",
                         access.url, ref, access=access)
                sha = _git(repo, "rev-parse", "--verify", "FETCH_HEAD^{commit}").decode("ascii").strip()
                projects = _read_projects(repo, sha)
                _git(repo, "update-ref", LAST_GOOD, sha)
                return projects
            except (OSError, ValueError) as exc:
                if fresh:
                    raise
                log.warning("Catalog refresh failed for %s (%s). Trying the last readable revision.", ref, exc)
                return _read_projects(repo, LAST_GOOD)
    except (OSError, ValueError) as exc:
        log.warning("No readable cached catalog for %s (%s)", ref, exc)
        raise CatalogUnavailable("Could not read the project catalog") from exc


def project_url(entry: dict) -> str | None:
    url = entry.get("url")
    if isinstance(url, str) and url.strip():
        try:
            return credential_free_url(url.strip())
        except ValueError:
            return None
    return None
