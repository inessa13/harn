"""Apply deltas in a disposable OpenSpec project for preflight and release."""

import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .interfaces import Blocked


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


def delta_paths(files):
    deltas = [path for path in files if path.startswith("specs/") and path.endswith("/spec.md")]
    if not deltas or any(len(path.split("/")) < 3 or any(part.startswith(".") for part in path.split("/"))
                         for path in deltas):
        raise Blocked("The approved OpenSpec change does not have a supported delta layout.")
    return sorted("openspec/" + path for path in deltas)


def archive_change(active, files, specs, parent):
    spec_paths = delta_paths(files)
    with TemporaryDirectory(prefix="harn-spec-sync-") as directory:
        root = Path(directory)
        for path, data in files.items():
            target = root / active / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for path in spec_paths:
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if specs.get(path) is not None:
                target.write_bytes(specs[path])
        name = Path(active).name
        try:
            process = subprocess.run(
                ["openspec", "archive", name, "--yes", "--json"], cwd=root,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60,
                env={"PATH": os.environ["PATH"], "HOME": directory, "OPENSPEC_TELEMETRY": "0", "NO_COLOR": "1"},
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError("OpenSpec archive timed out.") from exc
        try:
            payload = json.loads(process.stdout)
            if process.returncode == 1 and (diagnostic := repair_diagnostic(payload)):
                raise SyncRejected(parent, diagnostic)
            report = payload["archive"]
            if (process.returncode or report["change"] != name or "totals" not in report
                    or (root / active).exists()):
                raise ValueError
            archives = list((root / "openspec/changes/archive").glob(f"*-{name}"))
            if len(archives) != 1 or any(
                not (archives[0] / path).is_file() or (archives[0] / path).read_bytes() != data
                for path, data in files.items()
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise Blocked("OpenSpec rejected sync or archive. Check the canonical specs and deltas.") from None
        return {path: (root / path).read_bytes() for path in spec_paths if (root / path).is_file()}
