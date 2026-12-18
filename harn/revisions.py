"""Capture and validate the exact shared files that will be sent for approval."""

import hashlib
import os
import shutil
import subprocess
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo


class RevisionError(Exception):
    """A validation error suitable for the task topic."""


@dataclass(frozen=True)
class Snapshot:
    data: bytes
    digest: str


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


def capture(workspace_root: Path, task_id: int) -> Snapshot:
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
            for path in paths:
                try:
                    path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    raise RevisionError(f"File is not UTF-8: {path.relative_to(change)}.") from None
            specs = sorted((change / "specs").glob("**/spec.md"))
            if not specs:
                raise RevisionError("The shared change has no delta specs under specs/.")
            for path in [change / "proposal.md", change / "design.md", change / "tasks.md", *specs]:
                if not path.is_file() or not path.read_text(encoding="utf-8").strip():
                    raise RevisionError(f"Missing or empty artifact: {path.relative_to(change)}.")
            checked = subprocess.run(
                ["openspec", "validate", name, "--strict"], cwd=root, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, errors="replace", timeout=60,
                env={"PATH": os.environ["PATH"], "HOME": tmp, "OPENSPEC_TELEMETRY": "0", "NO_COLOR": "1"},
            )
            if checked.returncode:
                diagnostic = (checked.stderr or checked.stdout).strip().replace(tmp, ".")
                raise RevisionError(f"OpenSpec strict validation failed. {diagnostic[:1800]}")
            buffer = BytesIO()
            with ZipFile(buffer, "w") as archive:
                for path in paths:
                    info = ZipInfo(path.relative_to(change).as_posix())
                    info.compress_type = ZIP_DEFLATED
                    with path.open("rb") as src, archive.open(info, "w") as dest:
                        shutil.copyfileobj(src, dest)
            data = buffer.getvalue()
            return Snapshot(data, hashlib.sha256(data).hexdigest())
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
