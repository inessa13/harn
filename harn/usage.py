"""Persistent Responses API accounting owned by the internal model proxy."""

import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from .pricing import estimate


def initialize(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS responses (
                id INTEGER PRIMARY KEY, task_id INTEGER, response_id TEXT UNIQUE,
                model TEXT, tier TEXT, input_tokens INTEGER, cached_tokens INTEGER, output_tokens INTEGER,
                cost_units INTEGER, priced INTEGER NOT NULL DEFAULT 0,
                recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS task_usage ON responses(task_id);
        """)


def begin(path: Path, task_id: int | None) -> int:
    # A disconnect or proxy restart leaves an explicit gap in the totals.
    with closing(sqlite3.connect(path)) as db, db:
        return db.execute("INSERT INTO responses(task_id) VALUES (?)", (task_id,)).lastrowid


def count(value) -> int | None:
    return value if type(value) is int and 0 <= value < 2**63 else None


def label(value) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def record(path: Path, request_id: int, response: dict) -> None:
    metrics = response.get("usage")
    metrics = metrics if isinstance(metrics, dict) else {}
    details = metrics.get("input_tokens_details")
    cached = count(details.get("cached_tokens")) if isinstance(details, dict) else None
    inputs = count(metrics.get("input_tokens"))
    outputs = count(metrics.get("output_tokens"))
    if inputs is not None and cached is not None and cached > inputs:
        cached = None
    model, tier = label(response.get("model")), label(response.get("service_tier"))
    response_id = label(response.get("id"))
    cost, priced = estimate(model, tier, inputs, cached, outputs)
    with closing(sqlite3.connect(path)) as db, db:
        saved = db.execute("""
            UPDATE OR IGNORE responses SET response_id=?, model=?, tier=?, input_tokens=?,
                cached_tokens=?, output_tokens=?, cost_units=?, priced=? WHERE id=?
        """, (response_id, model, tier, inputs, cached, outputs, cost, priced, request_id))
        if not saved.rowcount:
            db.execute("DELETE FROM responses WHERE id=?", (request_id,))


def report(path: Path, task_id: int | None) -> str:
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        totals = db.execute("""
            SELECT COUNT(*) AS requests, COUNT(cost_units) AS estimated,
                   COALESCE(SUM(cost_units), 0) AS cost, COUNT(*) - SUM(priced) AS unpriced,
                   COALESCE(SUM(input_tokens), 0) AS inputs, COUNT(*) - COUNT(input_tokens) AS missing_input,
                   COALESCE(SUM(cached_tokens), 0) AS cached, COUNT(*) - COUNT(cached_tokens) AS missing_cache,
                   COALESCE(SUM(output_tokens), 0) AS outputs, COUNT(*) - COUNT(output_tokens) AS missing_output,
                   (SELECT COUNT(*) FROM responses WHERE task_id IS NULL) AS unattributed
            FROM responses WHERE ? IS NULL OR task_id=?
        """, (task_id, task_id)).fetchone()
    scope = f"Task #{task_id}" if task_id else "Service"
    cost = Decimal(totals["cost"]) / 10**10
    lines = [
        f"{scope} usage since accounting began · {totals['requests']} requests",
        f"Input tokens: {totals['inputs']} (cached: {totals['cached']})",
        f"Output tokens: {totals['outputs']}",
        f"Estimated token cost: USD {cost:.10f}".rstrip("0").rstrip("."),
    ]
    excluded = totals["requests"] - totals["estimated"]
    if excluded:
        lines.append(f"Excluded from cost: {excluded}. Missing rates: {totals['unpriced']}.")
        lines.append(f"Missing counts by request: input {totals['missing_input']}, "
                     f"cached input {totals['missing_cache']}, output {totals['missing_output']}.")
    if totals["unattributed"]:
        lines.append(f"Requests without a task: {totals['unattributed']} (included only in service totals).")
    return "\n".join(lines)
