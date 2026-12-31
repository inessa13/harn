from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic

from sqlalchemy.exc import OperationalError

from . import start_modes
from .display_state import PREPARATION, display


ACTIVE_STATES = (
    "NEW", "PREPARING", *start_modes.CONVERSATIONS, start_modes.LEAVING,
    "SPEC_DRAFTING", "WAITING_CLARIFICATION", "WAITING_APPROVAL",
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
    from . import release_progress

    issues = []
    try:
        async with engine.connect() as conn:
            await conn.exec_driver_sql("BEGIN")
            rows = (await conn.exec_driver_sql("""
                SELECT t.id, t.state, task.start_mode, t.missing, t.complete, coalesce(p.failed,0) AS title_failed,
                       CASE WHEN t.state='FAILED' AND json_valid(t.latest_failure)
                            THEN json_extract(t.latest_failure, '$.stage') END AS stage
                FROM task_topics t JOIN tasks task ON task.id=t.id LEFT JOIN topic_titles p ON p.chat_id=t.chat_id AND p.thread_id=t.thread_id
                WHERE t.chat_id=? ORDER BY t.id
            """, (chat_id,))).all()
            stages = Counter()
            for row in rows:
                if row.state in {"IMPLEMENTED", "RELEASED", "CLEANING_UP"} and not row.missing and not row.complete:
                    progress = await release_progress.load(conn, row.id)
                    if progress:
                        stages[release_progress.HEADLINES[progress.headline][1]] += 1
    except OperationalError:
        lines = ["In-progress tasks: unavailable"]
        issues.append("Task and topic-title problem data unavailable")
        available = False
    else:
        available = True
        active = Counter(display(row.state, row.start_mode) for row in rows if row.state in ACTIVE_STATES)
        lines = [f"In-progress tasks: {sum(active.values()) + sum(stages.values())}"]
        states = dict.fromkeys(("NEW", "Spec", *PREPARATION.values(), *ACTIVE_STATES))
        lines.extend(f"{state}: {active[state]}" for state in states if state in active)
        lines.extend(f"{stage}: {count}" for stage, count in sorted(stages.items()))
        failed = Counter()
        lost = []
        title_failures = 0
        for row in rows:
            if row.missing:
                if not row.complete:
                    lost.append(f"  #{row.id} {row.state}")
            elif row.state == "FAILED" and not row.complete:
                failed[row.stage if row.stage in ACTIVE_STATES else "unknown stage"] += 1
            elif row.title_failed:
                title_failures += 1
        if lost:
            issues.append(f"Tasks without topics requiring cleanup: {len(lost)}\n" + "\n".join(lost) +
                          "\n  Use /delete <id> in General for eligible tasks.")
        if failed:
            breakdown = ", ".join(f"{stage}: {count}" for stage, count in sorted(failed.items()))
            issues.append(f"Failed tasks: {sum(failed.values())} ({breakdown})")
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
