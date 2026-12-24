"""Build and reconcile the meta-repository sync and archive as one Git commit."""

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from .interfaces import Blocked, full_sha
from .recording import RecordingError


class SyncRejected(Blocked):
    def __init__(self, head, diagnostic, *, advanced=False):
        context = "A target spec advanced during finalization. " if advanced else ""
        super().__init__(f"{context}OpenSpec rejected sync or archive: {diagnostic}")
        self.head = head
        self.diagnostic = diagnostic


def repair_diagnostic(report):
    if not isinstance(report, dict) or report.get("archive", False) is not None:
        return None
    statuses = report.get("status")
    if not isinstance(statuses, list) or len(statuses) != 1 or not isinstance(statuses[0], dict):
        return None
    status = statuses[0]
    message = status.get("message")
    if status.get("code") == "archive_spec_validation_failed":
        return "A rebuilt canonical spec failed validation."
    if status.get("code") == "archive_spec_update_failed" and isinstance(message, str):
        for prefix, diagnostic in (
            ("ADDED", "An approved addition conflicts with a live requirement."),
            ("MODIFIED", "An approved modification could not match the live requirement."),
            ("REMOVED", "An approved removal could not match the live requirement."),
            ("RENAMED", "An approved rename conflicts with live requirement names."),
        ):
            if f" {prefix} failed for header " in message:
                return diagnostic
        if ": target spec does not exist;" in message:
            return "An approved operation targets a missing canonical spec."
        if ": target spec is structurally invalid and cannot be updated until fixed:" in message:
            return "A live canonical spec has invalid structure."
    return None


class Archive:
    def __init__(self, repo, task_id, stamp, recording):
        if type(stamp) is not int or not full_sha(recording):
            raise Blocked("Missing verified release date or approved recording commit.")
        self.repo = repo
        self.task_id = task_id
        self.stamp = stamp
        self.recording = recording
        self.active = repo.path
        self.destination = f"openspec/changes/archive/{datetime.fromtimestamp(stamp, UTC).date()}-task-{task_id}"
        deltas = [path for path in repo.files if path.startswith("specs/") and path.endswith("/spec.md")]
        if not deltas or any(len(path.split("/")) < 3 or any(part.startswith(".") for part in path.split("/"))
                             for path in deltas):
            raise Blocked("The approved OpenSpec change does not have a supported delta layout.")
        self.spec_paths = sorted("openspec/" + path for path in deltas)

    async def entry(self, head, path):
        return await self.repo.git("ls-tree", "-z", head, "--", path, env={"GIT_LITERAL_PATHSPECS": "1"})

    async def check_directories(self, parent):
        directories = {"openspec", "openspec/changes", "openspec/changes/archive", "openspec/specs"}
        for path in self.spec_paths:
            directories.update(str(parent) for parent in Path(path).parents if parent.parts)
        for path in sorted(directories):
            entry = await self.entry(parent, path)
            if entry and not entry.startswith(b"040000 tree "):
                raise Blocked(f"Expected a directory at {path} on the saved meta-repository branch.")

    async def archive_matches(self, head):
        active = await self.entry(self.recording, self.active)
        archive = await self.entry(head, self.destination)
        return bool(active and archive and active.partition(b"\t")[0] == archive.partition(b"\t")[0])

    async def inputs(self, parent, root, repair=None):
        for path, data in self.repo.files.items():
            target = root / self.active / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for path in self.spec_paths:
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            data = repair[path] if repair is not None and path in repair else await self.spec_bytes(parent, path)
            if data is not None:
                target.write_bytes(data)

    async def spec_bytes(self, parent, path):
        entry = await self.entry(parent, path)
        if not entry:
            return None
        if not entry.startswith(b"100644 blob "):
            raise Blocked(f"Expected a regular canonical specification at {path}.")
        blob = entry.partition(b"\t")[0].split()[-1].decode("ascii")
        return await self.repo.git("cat-file", "blob", blob)

    async def apply(self, parent, repair=None):
        with TemporaryDirectory(prefix="harn-spec-sync-") as directory:
            root = Path(directory)
            await self.inputs(parent, root, repair)
            name = Path(self.active).name
            process = await asyncio.create_subprocess_exec(
                "openspec", "archive", name, "--yes", "--json", cwd=root,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env={"PATH": os.environ["PATH"], "HOME": directory, "OPENSPEC_TELEMETRY": "0", "NO_COLOR": "1"},
            )
            try:
                stdout, _stderr = await asyncio.wait_for(process.communicate(), 60)
            except (TimeoutError, asyncio.CancelledError):
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                await process.communicate()
                raise
            try:
                payload = json.loads(stdout)
                if process.returncode == 1 and (diagnostic := repair_diagnostic(payload)):
                    raise SyncRejected(parent, diagnostic)
                report = payload["archive"]
                if (process.returncode or report["change"] != name or "totals" not in report
                        or (root / self.active).exists()):
                    raise ValueError
                archives = list((root / "openspec/changes/archive").glob(f"*-{name}"))
                if len(archives) != 1 or any(not (archives[0] / path).is_file() or
                    (archives[0] / path).read_bytes() != data for path, data in self.repo.files.items()):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                raise Blocked("OpenSpec rejected sync or archive. Check the live canonical specs against the approved deltas.") from None
            return {path: (root / path).read_bytes() for path in self.spec_paths if (root / path).is_file()}

    async def compatible_specs(self, parent, head):
        changed = [path for path in self.spec_paths if await self.entry(parent, path) != await self.entry(head, path)]
        if not changed:
            return None
        diagnostic = "A target spec advanced incompatibly during finalization. Review the saved branch."
        try:
            planned = await self.apply(parent)
            rebuilt = await self.apply(head)
        except SyncRejected as exc:
            if exc.head == head and changed:
                raise SyncRejected(head, exc.diagnostic, advanced=True) from None
            raise Blocked(diagnostic) from None
        except Blocked:
            raise Blocked(diagnostic) from None
        for path in changed:
            old = await self.spec_bytes(parent, path)
            new = await self.spec_bytes(head, path)
            desired = planned.get(path)
            actual = rebuilt.get(path)
            if desired == new == actual or (desired == old and actual == new):
                continue
            if None in (old, new, desired, actual):
                raise Blocked(diagnostic)
            with TemporaryDirectory(prefix="harn-spec-merge-") as directory:
                paths = [Path(directory) / label for label in ("live", "parent", "planned")]
                for file, content in zip(paths, (new, old, desired), strict=True):
                    file.write_bytes(content)
                try:
                    merged = await self.repo.git("merge-file", "--stdout", "--", *map(str, paths))
                except RecordingError:
                    raise Blocked(diagnostic) from None
            if merged != actual:
                raise Blocked(diagnostic)
        return rebuilt

    async def build_tree(self, parent, specs=None):
        await self.check_directories(parent)
        if not await self.entry(parent, self.active) or await self.entry(parent, self.destination):
            raise Blocked("The active OpenSpec change is missing or its archive path is already occupied.")
        await self.repo.verify_tree(parent)
        if specs is None:
            specs = await self.apply(parent)
        await self.repo.git("read-tree", parent)
        removed = [f"{self.active}/{path}" for path in self.repo.files]
        removed.extend(path for path in self.spec_paths if path not in specs)
        index = [b"0 " + b"0" * 40 + b"\t" + path.encode() for path in removed]
        for path, blob in self.repo.blobs.items():
            index.append(b"100644 " + blob + b"\t" + self.destination.encode() + path[len(self.active):])
        for path, data in specs.items():
            blob = await self.repo.git("hash-object", "--no-filters", "-w", "--stdin", data=data)
            index.append(b"100644 " + blob.strip() + b"\t" + path.encode())
        await self.repo.git("update-index", "-z", "--index-info", data=b"\0".join(index) + b"\0")
        return (await self.repo.git("write-tree")).decode().strip()

    async def prior_archive(self, head):
        if not await self.archive_matches(head):
            raise Blocked("The active change is absent and no matching approved archive is present.")
        commit = (await self.repo.git("rev-list", "--full-history", "-1", head,
                                      "--", self.destination)).decode().strip()
        parents = (await self.repo.git("show", "-s", "--format=%P", commit)).decode().split()
        if len(parents) == 1:
            parent, = parents
            try:
                if (not await self.entry(commit, self.active) and await self.archive_matches(commit)
                        and await self.repo.git("rev-parse", f"{commit}^{{tree}}") ==
                        (await self.build_tree(parent) + "\n").encode()):
                    return commit
            except SyncRejected:
                pass
        raise Blocked("The approved archive exists, but its associated spec sync could not be verified.")

    async def publish(self, branch, parent, candidate, save, *, repair_base=None, repair=None):
        repo = self.repo
        ref = f"refs/heads/{branch}"
        await repo.git("check-ref-format", ref, failure="The saved meta-repository branch is invalid.")
        head = await repo.fetch(ref)
        if not await repo.includes(self.recording, head):
            raise Blocked("The approved recording is not reachable on the saved meta-repository branch.")
        await repo.verify_tree(self.recording)
        for _attempt in range(3):
            if parent and not await repo.includes(parent, head):
                raise Blocked("The saved meta-repository branch was rewritten during finalization.")
            active = await self.entry(head, self.active)
            if candidate and await repo.includes(candidate, head):
                if active or not await self.archive_matches(head):
                    raise Blocked("The synced archive was changed or restored after the push.")
                return candidate
            if repair_base is not None and head != repair_base:
                raise Blocked("The saved meta-repository branch advanced during repair. Use /delete to retry on fresh state.")
            if not active:
                if repair_base is not None:
                    raise Blocked("The approved active change is missing; repair cannot proceed.")
                return await self.prior_archive(head)
            specs = None
            if repair_base is not None:
                await self.check_directories(head)
                if await self.entry(head, self.destination):
                    raise Blocked("The approved archive path is occupied; repair cannot proceed.")
                await repo.verify_tree(head)
                specs = await repair(self, head)
            elif parent and head != parent:
                if await repo.git("diff", "--name-only", parent, head, "--", self.active,
                                  self.destination):
                    raise Blocked("The change or archive advanced during finalization. Review the saved branch.")
                await self.check_directories(head)
                specs = await self.compatible_specs(parent, head)
            tree = await self.build_tree(head, specs)
            rebuilt = await repo.commit_tree(tree, head, str(self.stamp),
                                             f"Sync and archive OpenSpec change for task #{self.task_id}")
            if head == parent and rebuilt != candidate:
                raise Blocked("The journaled sync and archive commit could not be reproduced.")
            await save(head, rebuilt)
            parent, candidate = head, rebuilt
            failure = None
            try:
                await repo.push(ref, parent, candidate)
            except RecordingError as exc:
                failure = exc
            head = await repo.fetch(ref)
            if head == parent:
                raise failure or RecordingError("Could not confirm the sync and archive push on the saved branch.")
            if await repo.includes(candidate, head):
                if await self.entry(head, self.active) or not await self.archive_matches(head):
                    raise Blocked("The synced archive was changed or restored after the push.")
                return candidate
        raise RecordingError("The saved meta-repository branch is still advancing.")
