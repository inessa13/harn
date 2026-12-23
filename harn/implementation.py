"""Prepare a recorded revision and interpret the implementation turn."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from .revisions import RevisionError, approved_files

if TYPE_CHECKING:
    from .draft_runs import Run


class ImplementationError(Exception):
    """Safe to display in the task topic."""


def restore_change(root: Path, run: Run, archive: bytes) -> None:
    """Only the orchestrator can write the change's parent directory."""
    try:
        change = root.resolve() / str(run.task_id) / "openspec/changes" / f"task-{run.task_id}"
        files = approved_files(archive, run.sha256)
        if change.parent.resolve(strict=True) != change.parent or change.is_symlink():
            raise ImplementationError("Check the approved change path.")
        with TemporaryDirectory(dir=change.parent) as tmp:
            staged = Path(tmp) / "change"
            for name, contents in files.items():
                path = staged / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(contents)
            if change.exists():
                change.rename(Path(tmp) / "previous")
            staged.rename(change)
    except RevisionError as exc:
        raise ImplementationError(str(exc)) from exc
    except (OSError, RuntimeError) as exc:
        raise ImplementationError("Could not restore the approved working change.") from exc


def implementation_prompt(run: Run) -> str:
    if not run.resume_thread:
        raise ImplementationError("Implementation requires the saved Codex thread.")
    if not run.bases or set(run.bases) != set(run.projects):
        raise ImplementationError("Missing or inconsistent saved project bases.")
    return (
        f"Implement approved revision v{run.revision} (SHA-256 {run.sha256}, specification commit "
        f"{run.spec_commit}) in openspec/changes/task-{run.task_id}/. "
        "This approval supersedes previous requirements. Inspect and continue existing work. "
        f"{run.input} "
        f"Projects under repos/ with base SHAs and required checks: {json.dumps(run.bases)}. "
        "Use English. The system image is read-only. Use /tmp for tools and caches, run one check at a time "
        "and adapt installation steps to this worker. Report any check that cannot run and why. "
        "Install dependencies, run checks in each project, fix code and test issues within "
        "the approved requirements, and mark completed items in the working tasks.md. "
        f"Commit all project changes locally as harn on ai/task-{run.task_id}. Leave clean checkouts. "
        "Never push or change remotes. Return only one JSON object. For committed changes return "
        '{"changes":"what changed","tests":"commands and results"}. If all projects remain at their '
        'bases return {"no_changes":"where existing code satisfies requirements","tests":"commands and results"}. '
        "Only if an approved requirement must change, pause and return "
        '{"requirement":"affected requirement","reason":"why","options":["possible solution"]}.'
    )


def clarification(result: dict) -> str:
    options = "\n".join(f"- {option}" for option in result["options"])
    return (f"Implementation paused.\nRequirement: {result['requirement']}\nReason: {result['reason']}\n"
            f"Options:\n{options}\nReply to this message to revise the specification.")


def parse_implementation(message: str | None) -> dict:
    def valid(value):
        return isinstance(value, str) and value.strip() and "\0" not in value

    try:
        result = json.loads(message)
        json.dumps(result, ensure_ascii=False).encode("utf-8")
        if isinstance(result, dict):
            if result.keys() in ({"changes", "tests"}, {"no_changes", "tests"}) and all(map(valid, result.values())):
                return result
            if result.keys() == {"requirement", "reason", "options"}:
                options = result["options"]
                if (valid(result["requirement"]) and valid(result["reason"])
                        and isinstance(options, list) and options and all(map(valid, options))
                        and len(clarification(result).encode("utf-16-le")) <= 8192):
                    return result
    except (TypeError, ValueError, RecursionError):
        pass
    raise ImplementationError("Codex must report changes or existing coverage with tests, or request a requirement change.")


def report(result: dict, heads: dict[str, str], labels=None) -> str:
    summary = result.get("changes") or f"No changes required. {result['no_changes']}"
    commits = "\n".join(f"{alias}: {(labels or {}).get(alias, sha[:7])}" for alias, sha in sorted(heads.items()))
    return f"{summary}\nAgent tests: {result['tests']}\nLocal commits:\n{commits}"
