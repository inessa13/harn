"""Capture and validate the exact shared files that will be sent for approval."""

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

from .interfaces import Blocked
from .spec_blocks import diagnostics
from .spec_sync import SyncRejected, archive_change


class RevisionError(Exception):
    """A validation error suitable for the task topic."""


class RevisionConflict(RevisionError):
    """A draft problem the current Codex session can correct."""


@dataclass(frozen=True)
class Snapshot:
    data: bytes
    digest: str
    spec_paths: tuple[str, ...] = ()


def binding(run_id: str, revision: int, digest: str) -> str:
    # 128 bits of a digest leave room for a prefix in Telegram callback_data.
    return hashlib.sha256(f"{run_id}/{revision}/{digest}".encode()).hexdigest()[:32]


def snapshot_files(data: bytes, digest: str) -> dict[str, str | None]:
    """Verify a saved snapshot and read its files, including legacy binary entries."""
    if hashlib.sha256(data).hexdigest() != digest:
        raise RevisionError("The saved snapshot hash does not match.")
    files = {}
    try:
        with ZipFile(BytesIO(data)) as archive:
            for path in sorted(archive.namelist()):
                try:
                    files[path] = archive.read(path).decode("utf-8")
                except UnicodeDecodeError:
                    files[path] = None
    except (BadZipFile, OSError, RuntimeError) as exc:
        raise RevisionError("The saved snapshot could not be opened.") from exc
    return files


def copy_files(source: Path, destination: Path, root: Path, parents: set[Path]) -> None:
    resolved = source.resolve(strict=True)
    if not resolved.is_relative_to(root) or resolved in parents:
        raise RevisionError(f"Invalid link in the shared change: {source.relative_to(root)}.")
    if resolved.is_file():
        shutil.copyfile(resolved, destination)
    elif resolved.is_dir():
        destination.mkdir()
        for item in sorted(source.iterdir()):
            copy_files(item, destination / item.name, root, parents | {resolved})
    else:
        raise RevisionError(f"Expected a regular file or directory: {source.relative_to(root)}.")


def validate_change(root: Path, name: str, files: dict[str, bytes], canonical: dict[str, bytes]) -> None:
    """Only structured OpenSpec content errors qualify for a correction turn."""
    checked = subprocess.run(
        ["openspec", "validate", name, "--strict", "--json"], cwd=root, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, errors="replace", timeout=60,
        env={"PATH": os.environ["PATH"], "HOME": str(root), "OPENSPEC_TELEMETRY": "0", "NO_COLOR": "1"},
    )
    try:
        item, = json.loads(checked.stdout)["items"]
        if item["id"] != name or item["valid"] != (checked.returncode == 0):
            raise ValueError
        if checked.returncode == 1:
            issues = [f"{issue['path']}: {issue['message']}" for issue in item["issues"]
                      if issue["level"] != "INFO"]
            if issues:
                detail = diagnostics(canonical, files) or "\n".join(issues)
                raise RevisionConflict(f"OpenSpec strict validation failed. {detail[:1800]}")
        if checked.returncode:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise RevisionError("OpenSpec strict validation did not return a valid report.") from None
    try:
        archive_change(f"openspec/changes/{name}", files, canonical, None)
    except SyncRejected as exc:
        detail = diagnostics(canonical, files) or exc.diagnostic
        raise RevisionConflict(f"OpenSpec trial archive failed. {detail[:1800]}") from exc
    except (Blocked, TimeoutError) as exc:
        raise RevisionError(str(exc)) from exc


def capture(workspace_root: Path, task_id: int, canonical: dict[str, bytes] | None = None) -> Snapshot:
    canonical = canonical or {}
    name = f"task-{task_id}"
    task = workspace_root.resolve() / str(task_id)
    source = task / "openspec" / "changes" / name
    config = task / "openspec" / "config.yaml"
    try:
        if source.resolve(strict=True) != source or config.resolve(strict=True) != config or not config.is_file():
            raise RevisionError("Check the shared change and OpenSpec configuration paths.")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            change = root / "openspec" / "changes" / name
            change.parent.mkdir(parents=True)
            shutil.copyfile(config, root / "openspec/config.yaml")
            copy_files(source, change, source, set())
            paths = sorted(path for path in change.rglob("*") if path.is_file())
            files = {}
            for path in paths:
                try:
                    contents = path.read_bytes()
                    contents.decode("utf-8")
                    files[path.relative_to(change).as_posix()] = contents
                except UnicodeDecodeError:
                    raise RevisionError(f"File is not UTF-8: {path.relative_to(change)}.") from None
            specs = sorted((change / "specs").glob("**/spec.md"))
            if not specs:
                raise RevisionError("The shared change has no delta specs under specs/.")
            for path in [change / "proposal.md", change / "design.md", change / "tasks.md", *specs]:
                if not path.is_file() or not path.read_text(encoding="utf-8").strip():
                    raise RevisionError(f"Missing or empty artifact: {path.relative_to(change)}.")
            for relative, data in canonical.items():
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            if any(any(part.casefold() == ".git" for part in path.split("/")) or "\\" in path for path in files):
                raise RevisionError("The draft contains an invalid Git path.")
            validate_change(root, name, files, canonical)
            buffer = BytesIO()
            with ZipFile(buffer, "w") as archive:
                for relative, contents in files.items():
                    archive.writestr(ZipInfo(relative), contents, compress_type=ZIP_DEFLATED)
            data = buffer.getvalue()
            spec_paths = tuple("openspec/" + path.relative_to(change).as_posix() for path in specs)
            return Snapshot(data, hashlib.sha256(data).hexdigest(), spec_paths)
    except subprocess.TimeoutExpired as exc:
        raise RevisionError("OpenSpec strict validation timed out.") from exc
    except (OSError, UnicodeError, RuntimeError) as exc:
        raise RevisionError(f"Could not capture and validate the shared change: {exc}") from exc


def approved_files(data: bytes, digest: str) -> dict[str, bytes]:
    """Read regular files at safe, unique Git paths from the approved archive."""
    if hashlib.sha256(data).hexdigest() != digest:
        raise RevisionError("The saved snapshot hash does not match the approval.")
    files: dict[str, bytes] = {}
    try:
        with ZipFile(BytesIO(data)) as archive:
            for entry in archive.infolist():
                path = entry.orig_filename
                if (any(part in {"", ".", ".."} or part.casefold() == ".git" for part in path.split("/"))
                        or "\\" in path or "\0" in path or path in files):
                    raise RevisionError("The approved archive contains an invalid or duplicate file path.")
                mode = (entry.external_attr >> 16) & 0o170000
                if mode not in {0, 0o100000}:
                    raise RevisionError("The approved archive contains an entry that is not a regular file.")
                files[path] = archive.read(entry)
    except (BadZipFile, OSError, RuntimeError, NotImplementedError) as exc:
        raise RevisionError("The saved snapshot could not be opened.") from exc
    if not files:
        raise RevisionError("The approved archive is empty.")
    if any(parent.as_posix() in files for path in files for parent in PurePosixPath(path).parents):
        raise RevisionError("The approved archive uses the same path for a file and a directory.")
    return files
