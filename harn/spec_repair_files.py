"""Prepare isolated repair inputs and verify the worker's canonical edits."""

import json
import os
import re
import shutil
import stat
from collections import Counter

from docker.types import Mount

from .interfaces import Blocked


MAX_SPEC_BYTES = 512 * 1024
MAX_REPAIR_BYTES = 4 * 1024 * 1024
SAFE_PATH = re.compile(r"openspec/specs/(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)+spec\.md\Z")
REQUIREMENT = re.compile(r"^### Requirement:[ \t]*(.+?)[ \t]*\r?$", re.MULTILINE)
RENAME = re.compile(r"^- (?:FROM|TO): `### Requirement: (.+)`\r?$", re.MULTILINE)
SCENARIO = re.compile(r"^#### Scenario:[ \t]*(.+?)[ \t]*\r?$", re.MULTILINE)
REMOVED = re.compile(r"^## REMOVED Requirements[ \t]*\r?\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)


def workspace(settings, token):
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise Blocked("Invalid repair workspace identity.")
    root = settings.workspace_root.resolve()
    folder = root / ".spec-repairs" / token
    if folder.resolve() != folder:
        raise Blocked("The repair workspace contains an unexpected link.")
    return folder


def dispose(settings, token):
    folder = workspace(settings, token)
    if folder.exists():
        shutil.rmtree(folder)


def populate(settings, row, archive, originals):
    if any(not SAFE_PATH.fullmatch(path) for path in archive.spec_paths):
        raise Blocked("A canonical path cannot be safely mounted for repair.")
    if (any(len(data) > MAX_SPEC_BYTES for data in originals.values() if data is not None)
            or sum(len(data or b"") for data in originals.values()) > MAX_REPAIR_BYTES):
        raise Blocked("The canonical repair inputs exceed the workspace size limit.")
    dispose(settings, row.token)
    folder = workspace(settings, row.token)
    folder.mkdir(mode=0o700, parents=True)
    (folder / ".codex").mkdir(mode=0o700)
    (folder / "paths.json").write_text(json.dumps(archive.spec_paths), encoding="utf-8")
    for relative, data in archive.repo.files.items():
        target = folder / "inputs/approved" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    for path, data in originals.items():
        target = folder / "canonical" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data or b"")
        if data is not None:
            original = folder / "inputs/live" / path
            original.parent.mkdir(parents=True, exist_ok=True)
            original.write_bytes(data)


def mounts(settings, run):
    folder = workspace(settings, run.token)
    host_root = settings.host_workspace_root or settings.workspace_root.absolute()
    host = host_root / ".spec-repairs" / run.token
    paths = json.loads((folder / "paths.json").read_text(encoding="utf-8"))
    if not host.is_absolute() or not all(SAFE_PATH.fullmatch(path) for path in paths):
        raise Blocked("Invalid canonical repair mounts.")
    entries = [("inputs", True), ("canonical", True), (".codex", False)]
    entries.extend((f"canonical/{path}", False) for path in paths)
    result = []
    for name, read_only in entries:
        path = folder / name
        if path.resolve(strict=True) != path:
            raise Blocked("An unexpected link was found in a repair mount.")
        result.append(Mount(f"/task/{name}", str(host / name), type="bind", read_only=read_only))
    return result


def normalized(title):
    return " ".join(title.split()).casefold()


def requirements(document):
    text = (document or b"").decode("utf-8")
    matches = list(REQUIREMENT.finditer(text))
    return [(normalized(match[1]), text[match.start():matches[index + 1].start() if index + 1 < len(matches) else None].strip())
            for index, match in enumerate(matches)]


def verify_scope(path, original, candidate, delta):
    delta = delta.decode("utf-8")
    affected = {normalized(title) for title in [*REQUIREMENT.findall(delta), *RENAME.findall(delta)]}
    before, after = requirements(original), requirements(candidate)
    if [block for name, block in before if name not in affected] != [block for name, block in after if name not in affected]:
        raise Blocked(f"Repair would change unrelated requirements in {path}.")


def verify_scenarios(path, original, candidate, delta):
    removed = {normalized(name) for section in REMOVED.findall(delta.decode("utf-8"))
               for name in REQUIREMENT.findall(section)}
    before = Counter(normalized(title) for name, block in requirements(original) if name not in removed
                     for title in SCENARIO.findall(block))
    after = Counter(normalized(title) for _, block in requirements(candidate) for title in SCENARIO.findall(block))
    if before - after:
        raise Blocked(f"Repair would drop existing scenarios in {path} without an approved removal.")


def read_edits(settings, token, originals, approved):
    root = workspace(settings, token) / "canonical"
    paths = {path.relative_to(root).as_posix() for path in root.rglob("*") if not path.is_dir() or path.is_symlink()}
    if paths != set(originals):
        raise Blocked("The repair produced out-of-scope paths.")
    repaired = {}
    total = 0
    for path, original in originals.items():
        target = root / path
        if target.resolve(strict=True) != target:
            raise Blocked("The repair produced an unsafe file type.")
        with os.fdopen(os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise Blocked("The repair produced an unsafe file type.")
            data = handle.read(MAX_SPEC_BYTES + 1)
        total += len(data)
        if len(data) > MAX_SPEC_BYTES or total > MAX_REPAIR_BYTES or b"\0" in data:
            raise Blocked("The repaired spec is too large or is not plain text.")
        data.decode("utf-8")
        if data != (original or b""):
            verify_scope(path, original, data, approved[path.removeprefix("openspec/")])
            repaired[path] = data
    return repaired


async def validate(settings, token, archive, head):
    originals = {path: await archive.spec_bytes(head, path) for path in archive.spec_paths}
    try:
        edits = read_edits(settings, token, originals, archive.repo.files)
        synced = await archive.apply(head, edits)
        for path, original in originals.items():
            delta = archive.repo.files[path.removeprefix("openspec/")]
            verify_scope(path, original, synced.get(path), delta)
            verify_scenarios(path, original, synced.get(path), delta)
    except (OSError, UnicodeError, ValueError) as exc:
        raise Blocked("The canonical repair edits could not be safely validated.") from exc
    return synced
