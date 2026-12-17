import os
import subprocess
import tempfile
import tomllib
from pathlib import Path


class CatalogUnavailable(Exception):
    pass


def load_catalog(repository_url: str) -> dict[str, dict]:
    """Прочитать projects.toml из HEAD основной ветки без запуска checkout."""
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
            raise ValueError("Некорректная таблица [projects]")
        return projects
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        raise CatalogUnavailable("Не удалось прочитать каталог проектов") from exc
