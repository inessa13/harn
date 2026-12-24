"""Prepare isolated repair inputs and verify the worker's canonical edits."""

import json
import os
import re
import shutil
import stat
from collections import Counter

from docker.types import Mount

from .canonical import SAFE_PATH
from .interfaces import Blocked
from .spec_blocks import RENAME, REQUIREMENT, SCENARIO, normalized, omissions, operations, requirements


MAX_SPEC_BYTES = 512 * 1024
MAX_REPAIR_BYTES = 4 * 1024 * 1024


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


def populate(settings, row, archive, live):
    originals = {path: live.get(path) for path in archive.spec_paths}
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
    (folder / "inputs/live/openspec/specs").mkdir(parents=True)
    for path, data in live.items():
        original = folder / "inputs/live" / path
        original.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(data)
    for path, data in originals.items():
        target = folder / "canonical" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        delta = archive.repo.files[path.removeprefix("openspec/")]
        target.write_bytes(reconstruct(path, data, delta))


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


def reconstruct(path, original, delta):
    """Derive missing targets and retained scenarios entirely from trusted inputs."""
    text = (original or b"").decode()
    live = requirements(original)
    existing = dict(live)
    if len(existing) != len(live):
        raise Blocked(f"Resolve duplicate requirement names in {path} before repair.")
    additions = []
    reserved = set(existing) | {normalized(title) for title in REQUIREMENT.findall(delta.decode())}
    renamed = {normalized(title) for title in RENAME.findall(delta.decode())}
    for title, approved in operations(delta, "MODIFIED"):
        name = normalized(title)
        current = existing.get(name)
        if name in renamed:
            continue
        if not current:
            additions.append(approved)
            continue
        if REQUIREMENT.findall(current) != [title]:
            raise Blocked(f"Resolve ambiguous spelling of '{title}' in {path} before repair.")
        missing = omissions(current, approved)
        if not missing:
            continue
        if len(set(SCENARIO.findall(current))) != len(SCENARIO.findall(current)):
            raise Blocked(f"Disambiguate duplicate scenarios under '{title}' in {path} before repair.")
        heading = f"Preserved scenarios for {title}"
        if normalized(heading) in reserved | renamed:
            raise Blocked(f"Resolve the existing '{heading}' in {path} before moving scenarios.")
        reserved.add(normalized(heading))
        # OpenSpec replaces the whole source block and refuses any lost names.
        # Stage the approved source and move only the omitted scenarios verbatim.
        text = text.replace(current, approved, 1)
        additions.append(f"### Requirement: {heading}\n\n"
                         f"The system SHALL retain the following behavior from {title}.\n\n"
                         + "\n\n".join(raw for _, raw in missing))
    if additions:
        if not original:
            capability = path.split("/")[-2]
            text = (f"# {capability} Specification\n\n## Purpose\n\n"
                    f"Define the approved behavior for {capability}.\n\n## Requirements")
        elif not re.search(r"^## Requirements[ \t]*\r?$", text, re.MULTILINE) or re.search(
                r"^## ", text.split("## Requirements", 1)[-1], re.MULTILINE):
            raise Blocked(f"Resolve the ambiguous requirements section in {path} before repair.")
        text = text.rstrip("\r\n") + "\n\n" + "\n\n".join(additions) + "\n"
    return text.encode()


def verify_scope(path, original, candidate, delta, *, synced=False):
    expected = reconstruct(path, original, delta)
    before, after = requirements(expected), requirements(candidate)
    staged, actual = dict(before), dict(after)
    if len(actual) != len(after):
        raise Blocked(f"Repair would duplicate a requirement in {path}.")
    added = {normalized(name): block for name, block in operations(delta, "ADDED")}
    approved = added | {normalized(name): block for name, block in operations(delta, "MODIFIED")}
    removed = {normalized(name) for name, _ in operations(delta, "REMOVED")}
    renames = [normalized(name) for name in RENAME.findall(delta.decode())]
    affected = approved.keys() | removed | set(renames)
    if not expected and not synced and candidate:
        raise Blocked(f"Leave {path} empty for OpenSpec to create from the approved additions.")
    if expected:
        prefix = REQUIREMENT.split(expected.decode(), 1)[0].strip()
        if REQUIREMENT.split((candidate or b"").decode(), 1)[0].strip() != prefix:
            raise Blocked(f"Repair would change the canonical preamble in {path}.")
    untouched = [block for name, block in before if name not in affected]
    if untouched != [block for name, block in after if name not in affected]:
        raise Blocked(f"Repair would change unrelated requirements or preserved scenarios in {path}.")
    if synced:
        for name, block in approved.items():
            if actual.get(name) != block:
                raise Blocked(f"The synced '{name}' in {path} differs from the approved requirement.")
        for source, target in zip(renames[::2], renames[1::2], strict=True):
            if source in staged and target not in approved:
                previous = staged[source].partition("\n")[2]
                if target not in actual or actual[target].partition("\n")[2] != previous:
                    raise Blocked(f"Repair would change the renamed requirement '{source}' in {path}.")
    else:
        # A worker may reconcile a colliding addition or align an affected
        # requirement with its approved block, never invent replacement text.
        for name, block in after:
            if block != staged.get(name) and block != approved.get(name):
                raise Blocked(f"Repair would introduce unapproved content for '{name}' in {path}.")
        for name in staged.keys() - actual.keys():
            if name not in added:
                raise Blocked(f"Repair would remove '{name}' from {path}.")


def verify_scenarios(path, original, candidate, delta):
    removed = {normalized(name) for name, _ in operations(delta, "REMOVED")}
    renames = [normalized(name) for name in RENAME.findall(delta.decode())]
    renamed = dict(zip(renames[::2], renames[1::2], strict=True))
    actual = dict(requirements(candidate))
    live = dict(requirements(original))
    expected = dict(requirements(reconstruct(path, original, delta)))
    for name, block in live.items():
        if name in removed:
            continue
        target = renamed.get(name, name)
        preserved = normalized("Preserved scenarios for " + name)
        names = Counter(SCENARIO.findall(actual.get(target, "")))
        if preserved in expected and preserved not in live:
            if preserved in actual and actual[preserved] != expected[preserved]:
                raise Blocked(f"Repair would alter preserved scenarios for '{name}' in {path}.")
            names.update(SCENARIO.findall(actual.get(preserved, "")))
        missing = Counter(SCENARIO.findall(block)) - names
        if missing:
            raise Blocked(f"Repair would drop existing scenarios in {path} without an approved removal: "
                          + ", ".join(missing) + ".")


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
        delta = approved[path.removeprefix("openspec/")]
        if data == (original or b""):
            data = reconstruct(path, original, delta)
        total += len(data)
        if len(data) > MAX_SPEC_BYTES or total > MAX_REPAIR_BYTES or b"\0" in data:
            raise Blocked("The repaired spec is too large or is not plain text.")
        data.decode("utf-8")
        if data != (original or b""):
            verify_scope(path, original, data, delta)
            repaired[path] = data
    return repaired


async def validate(settings, token, archive, head):
    originals = {path: await archive.spec_bytes(head, path) for path in archive.spec_paths}
    try:
        edits = read_edits(settings, token, originals, archive.repo.files)
        synced = await archive.apply(head, edits)
        for path, original in originals.items():
            delta = archive.repo.files[path.removeprefix("openspec/")]
            verify_scope(path, original, synced.get(path), delta, synced=True)
            verify_scenarios(path, original, synced.get(path), delta)
    except (OSError, UnicodeError, ValueError) as exc:
        raise Blocked("The canonical repair edits could not be safely validated.") from exc
    return synced
