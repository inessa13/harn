import os
import subprocess
import tempfile
import tomllib
from pathlib import Path


class CatalogUnavailable(Exception):
    pass


def load_catalog(repository_url: str) -> dict[str, dict]:
    """Read projects.toml from the default branch at HEAD without checking out the repository."""
    try:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "meta.git"
            subprocess.run(
                [
                    "git",
                    "clone",
                    "--quiet",
                    "--bare",
                    "--depth=1",
                    "--single-branch",
                    "--no-tags",
                    "--",
                    repository_url,
                    str(repo),
                ],
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                check=True,
                timeout=60,
                capture_output=True,
            )
            result = subprocess.run(
                ["git", "-C", str(repo), "show", "HEAD:projects.toml"],
                check=True,
                timeout=10,
                capture_output=True,
            )
        projects = tomllib.loads(result.stdout.decode("utf-8"))["projects"]
        if not isinstance(projects, dict) or not all(
            isinstance(v, dict) for v in projects.values()
        ):
            raise ValueError("Invalid [projects] table")
        return projects
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        raise CatalogUnavailable("Could not read the project catalog") from exc


def project_url(entry: dict) -> str | None:
    url = entry.get("url")
    return url.strip() if isinstance(url, str) and url.strip() else None
