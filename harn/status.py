from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic

from sqlalchemy.exc import OperationalError


ACTIVE_STATES = (
    "NEW", "PREPARING", "SPEC_DRAFTING", "WAITING_CLARIFICATION", "WAITING_APPROVAL",
    "RECORDING_SPEC", "IMPLEMENTING", "VERIFYING", "PUBLISHING",
)
FRESHNESS = 90
FAULT_GRACE = 30


@dataclass
class LoopProgress:
    deadline: float
    observed: bool = False
    fault_since: float | None = None
    fault_count: int = 0
    stopped: bool = False


current_loop: ContextVar[LoopProgress | None] = ContextVar("current_loop", default=None)


def checkpoint(*, recover: bool = True) -> None:
    progress = current_loop.get()
    if progress is not None:
        progress.deadline = monotonic() + FRESHNESS
        progress.observed = True
        if recover:
            progress.fault_since = None
            progress.fault_count = 0


def working(seconds: float) -> None:
    progress = current_loop.get()
    if progress is not None:
        progress.deadline = monotonic() + max(FRESHNESS, seconds)


def retrying(delay: float = 0) -> None:
    progress = current_loop.get()
    if progress is not None:
        now = monotonic()
        if progress.fault_since is None:
            progress.fault_since = now
        progress.fault_count += 1
        progress.deadline = now + delay + FRESHNESS


class LoopHealth:
    def __init__(self):
        self.loops: dict[str, LoopProgress] = {}

    def track(self, group, name, worker, *args) -> None:
        progress = self.loops[name] = LoopProgress(monotonic() + FRESHNESS)

        async def run():
            token = current_loop.set(progress)
            try:
                await worker(*args)
            finally:
                progress.stopped = True
                current_loop.reset(token)

        group.create_task(run())

    def summary(self) -> tuple[str, list[str]]:
        now = monotonic()
        problems = []
        for name, progress in self.loops.items():
            if progress.stopped:
                problems.append(f"{name} stopped")
            elif now >= progress.deadline:
                problems.append(f"{name} stalled")
            elif (progress.fault_count > 1 and progress.fault_since is not None
                  and now - progress.fault_since >= FAULT_GRACE):
                problems.append(f"{name} retrying after errors")
        if problems:
            return "Degraded", problems
        if not self.loops or any(not loop.observed or loop.fault_since is not None for loop in self.loops.values()):
            return "Unknown", []
        return "Healthy", []


async def forum_status(engine, health: LoopHealth, chat_id: int) -> str:
    issues = []
    try:
        async with engine.connect() as conn:
            rows = (await conn.exec_driver_sql("""
                SELECT t.state,
                       CASE WHEN t.state = 'FAILED' AND json_valid(t.latest_failure)
                            THEN json_extract(t.latest_failure, '$.stage') END AS stage,
                       count(*) AS total, sum(coalesce(p.failed, 0)) AS title_failures
                FROM tasks t LEFT JOIN topic_titles p USING (chat_id, thread_id)
                WHERE t.chat_id = ?
                GROUP BY t.state, stage
            """, (chat_id,))).all()
    except OperationalError:
        lines = ["In-progress tasks: unavailable"]
        issues.append("Task and topic-title problem data unavailable")
        available = False
    else:
        available = True
        active = {row.state: row.total for row in rows if row.state in ACTIVE_STATES}
        lines = [f"In-progress tasks: {sum(active.values())}"]
        lines.extend(f"{state}: {active[state]}" for state in ACTIVE_STATES if state in active)
        failed = {}
        for row in rows:
            if row.state == "FAILED":
                stage = row.stage if row.stage in ACTIVE_STATES else "unknown stage"
                failed[stage] = failed.get(stage, 0) + row.total
        if failed:
            breakdown = ", ".join(f"{stage}: {count}" for stage, count in sorted(failed.items()))
            issues.append(f"Failed tasks: {sum(failed.values())} ({breakdown})")
        title_failures = sum(row.title_failures for row in rows)
        if title_failures:
            issues.append(f"Topic title synchronization failures: {title_failures}")

    state, loop_issues = health.summary()
    if not available and state == "Healthy":
        state = "Unknown"
    lines.insert(0, f"Orchestrator: {state}")
    issues.extend(loop_issues)
    if issues:
        lines.extend(["Problems:", *(f"- {issue}" for issue in issues)])
    else:
        lines.append("Problems: none known" if state == "Healthy" else "Problems: loop health not yet established")
    return "\n".join(lines)
