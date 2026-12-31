import re
from datetime import UTC, datetime
from typing import NamedTuple

from . import start_modes
from .catalog import project_url
from .display_state import display
from .git_urls import credential_free_url
from .storage import DRAFTING_NOTICE, Task


class Command(NamedTuple):
    command: str
    description: str


COMMANDS = [
    Command(command="help", description="List available commands"),
    Command(command="repos", description="List repository names, URLs and branches"),
    Command(command="status", description="Show task and release progress or orchestrator status in General"),
    Command(command="actions", description="Show task status with available actions and links"),
    Command(command="details", description="Show task details, release timings, checks and recovery actions"),
    Command(command="retry", description="Retry preparation, exploration, drafting, recording, implementation, verification or publication"),
    Command(command="model", description="Show the forum model or choose it in General"),
    Command(command="usage", description="Show task totals and Codex sessions, or service usage in General"),
    Command(command="clearchat", description="Confirm clearing recent tracked messages in this topic"),
    Command(command="notes", description="Toggle notes mode in this dedicated topic"),
    Command(command="ask", description="Exit a pre-draft conversation or toggle review questions"),
    Command(command="delete", description="Clean up task artifacts. In General use /delete <id> for a missing topic."),
    Command(command="decline", description="Stop a pre-release task in its dedicated topic."),
    Command(command="auto", description="Toggle automatic progression for this task"),
    Command(command="rel", description="Show active releases, Git tags and deployment history"),
    Command(command="rollback", description="Confirm a prior successful deployment, e.g. /rollback reverse-proxy [SHA]"),
]
TEXT_LIMIT = 4096
EXAMPLE = "api: Verify the API response"
HELP = "\n".join(f"/{item.command} — {item.description}" for item in COMMANDS)
TOPIC_HINT = "Open the task's dedicated topic to use this command."
CHAT_HINT = "Use /status to see this task or /help for available commands."
REPOS_USAGE = "Usage: /repos [positive page number], for example /repos 2."


def available_aliases(catalog: dict[str, dict]) -> list[str]:
    return sorted(alias for alias, entry in catalog.items() if project_url(entry))


def repository_page(catalog: dict[str, dict], requested: str, settings=None) -> str:
    def branch(value):
        return value if isinstance(value, str) and value.strip() else "Default branch"

    values = []
    for alias in available_aliases(catalog):
        url = project_url(catalog[alias])
        scp_user = re.match(r"([^/@:]+)@[^/:]+:", url)
        if not scp_user or scp_user[1] == "git":
            values.append([alias, url, branch(catalog[alias].get("target_branch"))])
    if not values:
        values.append(["There are no available project repositories."])
    if settings:
        values.insert(0, ["selfmeta (Meta-repository)", credential_free_url(str(settings.meta_repo_url)),
                          branch(settings.meta_repo_branch)])
    rows = [" | ".join(entry) for entry in values]
    compact = all(len(row) <= 100 and "\n" not in row and "\r" not in row for row in rows)
    separator = "\n" if compact else "\n\n"
    blocks = rows if compact else ["\n".join(entry) for entry in values]
    capacity = TEXT_LIMIT - len(f"\nNext: /repos {len(values)}")
    pages: list[str] = []
    page = ""
    for block in blocks:
        candidate = f"{page}{separator}{block}" if page else block
        if page and len(candidate.encode("utf-16-le")) > capacity * 2:
            pages.append(page)
            page = block
        else:
            page = candidate
    pages.append(page)
    total = len(pages)
    digits = requested.lstrip("0")
    if not digits or len(digits) > len(str(total)) or int(digits) > total:
        return "That repository page is unavailable. Use /repos 1."
    number = int(digits)
    footer = f"\nNext: /repos {number + 1}" if number < total else ""
    return pages[number - 1] + footer


def task_progress(task: Task) -> list[str]:
    lines = []
    if task.progress:
        lines.append(task.progress)
    elif task.state == "NEW" and task.start_mode != start_modes.CHOICE:
        lines.append("Workspace preparation is queued.")
    elif task.state == "PREPARING":
        lines.append("Preparing the workspace.")
    elif task.state in start_modes.CONVERSATIONS:
        lines.append("A conversation turn is queued or running." if task.conversation_pending else "Waiting for your message.")
    elif task.state == "SPEC_DRAFTING":
        lines.append({"queued": "Drafting is queued.", "reserved": "Drafting is starting.",
                      "launched": "Drafting is running.", "completed": "Draft is saved."}.get(
                          task.drafting, "Use /retry to start drafting."))
    elif task.state == "WAITING_CLARIFICATION":
        lines.append("Answer the current question in this topic." if task.prompt_sent else "The question is waiting for delivery.")
    elif task.state == "WAITING_APPROVAL":
        review = f"Revision v{task.revision}" if task.revision is not None else "Specification review"
        lines.append(f"{review}: " + ("waiting for approval." if task.card_sent else "waiting for delivery."))
    elif task.state == "RECORDING_SPEC":
        lines.append("Recording the approved specification." if task.recording_scheduled else "Use /retry to record the approval.")
    elif task.state == "IMPLEMENTING":
        lines.append({"queued": "Implementation is queued.", "reserved": "Implementation is starting.",
                      "launched": "Implementation is running."}.get(task.implementation, "Use /retry to start implementation."))
    elif task.state in {"VERIFYING", "PUBLISHING"}:
        lines.append("Waiting for independent checks." if task.state == "VERIFYING" else "Preparing publication.")
    elif task.state == "FAILED" and task.failure:
        failure = task.failure
        summary = " ".join(failure.reason.split())
        suffix = f" · {failure.project}" if failure.project else ""
        lines.append(f"Blocked at {failure.stage}{suffix}: {summary[:277]}{'…' if len(summary) > 277 else ''}")
    if task.artifact_state:
        recovery = " Use /delete to retry." if task.artifact_state in {"blocked", "failed"} else ""
        lines.append(f"Artifact cleanup: {task.artifact_state}.{recovery}")
    return lines


def utc_timestamp(value: datetime | str | None) -> str:
    if not value:
        return "unknown"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return "unknown"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


def task_details(task: Task) -> str:
    fields = [
        f"Task #{task.id} · {display(task.state, task.start_mode)}",
        f"Created: {utc_timestamp(task.created_at)}",
        f"Automation: {'on' if task.auto_enabled else 'off'}",
        f"Repositories: {', '.join(task.projects)}",
        f"Description:\n{task.description}",
    ]
    if task.state == "NEW" and task.start_mode == start_modes.CHOICE:
        fields.append(start_modes.CHOOSE + " Use /ask to show the buttons again.")
        fields.append("Explore inspects the repositories. Ask starts a read-only conversation. Draft specification comes later.")
    elif task.state in start_modes.CONVERSATIONS:
        fields.append(f"{start_modes.LABELS[task.state]} is active. Send a message or use /ask to return to the choices.")
        if task.conversation_pending:
            fields.append("A conversation turn is queued or running.")
        elif task.draft_action:
            fields.append("Use Draft specification on the latest result when you are ready to draft.")
    elif task.state == start_modes.LEAVING:
        fields.append("Returning to the start choices after accepted conversation turns finish.")
    elif task.state in {"NEW", "PREPARING"} and task.start_mode in start_modes.LABELS:
        label = start_modes.LABELS[task.start_mode]
        fields.append(f"Preparation for {label} is queued." if task.state == "NEW" else f"Preparing for {label}.")
    if task.state == "SPEC_DRAFTING":
        messages = {
            None: "The workspace is ready. Use /retry in this topic to start drafting.",
            "queued": DRAFTING_NOTICE,
            "reserved": DRAFTING_NOTICE,
            "launched": "Specification drafting is running.",
            "completed": "The drafting result is saved.",
        }
        fields.append(messages[task.drafting])
    if task.state == "WAITING_APPROVAL":
        if task.card_sent:
            fields.append(f"Open Read v{task.revision} on the review card or send requested edits in this topic. "
                          "The card offers approval when all files are readable.")
        else:
            fields.append(f"Revision v{task.revision} is waiting for delivery to this topic.")
    if task.state == "WAITING_CLARIFICATION":
        fields.append("Answer the current question in this topic to continue drafting." if task.prompt_sent
                      else "The clarification questions are waiting for delivery to this topic.")
    if task.spec_url:
        fields.append(f"Recorded revision v{task.approved_revision}: {task.spec_commit[:7]}")
    elif task.state == "RECORDING_SPEC":
        if task.recording_candidate:
            fields.append(f"Recording revision v{task.approved_revision}. Checking commit {task.recording_candidate[:7]}.")
        elif task.recording_scheduled:
            fields.append(f"Recording approved revision v{task.approved_revision} is queued.")
        else:
            fields.append("Use /retry in this topic to record the saved approval.")
    if task.state == "IMPLEMENTING":
        fields.append({
            None: "Use /retry in this topic to start implementation.",
            "queued": "Implementation is queued.",
            "reserved": "Implementation is reserved.",
            "launched": "Implementation is running.",
        }[task.implementation])
    if task.implementation_notice:
        fields.append(task.implementation_notice)
    if task.verification:
        fields.append(task.verification)
    elif task.state == "VERIFYING":
        fields.append("Use /retry in this topic to start independent verification.")
    if task.publication:
        fields.append(task.publication)
    if task.artifact_details:
        fields.append(task.artifact_details)
    if task.state == "FAILED" and task.failure:
        fields.extend(["\nLatest execution failure", f"Stage: {task.failure.stage}"])
        if task.failure.project is not None:
            fields.append(f"Repository: {task.failure.project}")
        fields.append(f"Reason: {task.failure.reason}")
        if (not task.artifact_state and task.failure.stage in {"PREPARING", start_modes.EXPLORE}
                and task.start_mode in start_modes.LABELS):
            fields.append(f"Use /retry to resume {start_modes.LABELS[task.start_mode]}.")
    return "\n".join(fields)
