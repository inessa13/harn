import json
from typing import NamedTuple

from .catalog import project_url
from .storage import DRAFTING_NOTICE, Task


class Command(NamedTuple):
    command: str
    description: str


COMMANDS = [
    Command(command="help", description="Show commands and how to register a task"),
    Command(command="repos", description="List repository aliases. Type /repos+ for all settings."),
    Command(command="status", description="Show this topic's task ID and state"),
    Command(command="details", description="Show this topic's task details"),
    Command(command="retry", description="Retry preparation, drafting, recording, implementation, verification or publication"),
    Command(command="model", description="Show the forum model or choose it in General"),
    Command(command="clearchat", description="Confirm clearing recent tracked messages in this topic"),
    Command(command="notes", description="Toggle notes mode in this dedicated topic"),
    Command(command="ask", description="Toggle questions for the agent during draft review"),
    Command(command="delete", description="Delete this task's workspace and recorded OpenSpec change"),
    Command(command="releases", description="List staging releases or show a project's history"),
    Command(command="rollback", description="Request a rollback to a successful staging release"),
]
TEXT_LIMIT = 4096
EXAMPLE = "repos: api\nVerify the API response"
HELP = "\n".join(f"/{item.command} — {item.description}" for item in COMMANDS) + (
    "\n\nUse /help, /repos and /repos+ in any topic, including General. "
    "Use /delete in the task's topic to confirm removal of its local workspace and recorded OpenSpec change "
    "from saved meta-repository branch tips, without deleting Git history or chat messages. "
    "Use /releases [project [page]] or /rollback project [SHA] in any topic. "
    "Task history covers registered projects only. Standalone rollback works across projects. "
    "Only the requester can confirm a rollback. In a DONE task use /details to select and confirm a release. "
    "Rebase updates a PR after verification. Release rebases when needed and asks again after conflicts. "
    "Reply to the latest rebase question or use Cancel rebase. Retry from /details. "
    "In a dedicated topic, register a task with a message like this:\n"
    f"{EXAMPLE}\n\nUse /status and /details in the task's topic. "
    "Newly prepared tasks start drafting automatically. For tasks prepared before the upgrade, "
    "send /retry in the task's topic. Repeated requests queue one run for that task. "
    "Use /retry to record a specification approved before the upgrade. "
    "Use /retry to start implementation for tasks recorded before the upgrade. "
    "Use /retry to start verification for tasks left in VERIFYING before the upgrade. "
    "After a failure, check /details and send /retry in the same topic. "
    "For a defect, /retry resumes implementation. For an infrastructure failure, it repeats the interrupted check. "
    "After a publication failure, /retry resumes publication only and keeps confirmed PRs. "
    "Reply to the current clarification message to continue drafting. "
    "Use /model in any topic to see the forum model. Choose a different model in General. "
    "Use /notes in a dedicated topic to toggle notes mode; ordinary messages are ignored until task mode is restored. "
    "Use /ask while a draft awaits approval to ask questions as ordinary topic messages. "
    "Turn /ask off and reply to the review to request edits. "
    "Any allowlisted member can use /clearchat in General or a dedicated topic. Confirm or cancel within ten minutes; deletion is permanent. "
    "It covers tracked messages under 48 hours old, through the command. "
    "Messages from before tracking began are untracked and stay in the topic. The bot needs the Delete messages "
    "administrator right (can_delete_messages)."
)
TOPIC_HINT = "Open the task's dedicated topic to use this command."
CHAT_HINT = "Use /status to see this task or /help for available commands."
REPOS_USAGE = "Usage: /repos [positive page number], for example /repos 2."


def available_aliases(catalog: dict[str, dict]) -> list[str]:
    return sorted(alias for alias, entry in catalog.items() if project_url(entry))


def repository_details(catalog: dict[str, dict]) -> str:
    blocks = []
    for alias in available_aliases(catalog):
        lines = [alias]
        for key, value in catalog[alias].items():
            lines.append(f"{key} = {json.dumps(value, ensure_ascii=False, default=str)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) or "There are no available repositories."


def repository_page(catalog: dict[str, dict], requested: str) -> str:
    aliases = available_aliases(catalog)
    if not aliases:
        return "There are no available repositories."

    # Reserve room for navigation even when a single TOML key spans multiple pages.
    upper_bound = sum(len(alias) + 1 for alias in aliases)
    capacity = TEXT_LIMIT - len(f"Repositories ({upper_bound}/{upper_bound})\n\nNext: /repos {upper_bound}")
    pages: list[list[str]] = [[]]
    size = 0
    for alias in aliases:
        for start in range(0, max(1, len(alias)), capacity):
            part = alias[start:start + capacity]
            if pages[-1] and size + 1 + len(part) > capacity:
                pages.append([])
                size = 0
            if pages[-1]:
                size += 1  # Newline between aliases.
            pages[-1].append(part)
            size += len(part)
    total = len(pages)
    digits = requested.lstrip("0")
    if len(digits) > len(str(total)) or int(digits) > total:
        return f"Available repository pages: 1–{total}. Use /repos 1."
    number = int(digits)
    listing = "\n".join(pages[number - 1])
    footer = f"\nNext: /repos {number + 1}" if number < total else ""
    return f"Repositories ({number}/{total})\n{listing}{footer}"


def task_details(task: Task) -> str:
    fields = [
        f"Task #{task.id} · {task.state}",
        f"Created: {task.created_at or 'unknown'}",
        f"Repositories: {', '.join(task.projects)}",
        f"Description:\n{task.description}",
    ]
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
            fields.append(f"Open Read v{task.revision} on the review card or reply to the card or summary with requested edits. "
                          "The card offers approval when all files are readable.")
        else:
            fields.append(f"Revision v{task.revision} is waiting for delivery to this topic.")
    if task.state == "WAITING_CLARIFICATION":
        fields.append("Reply to the current question message to continue drafting." if task.prompt_sent
                      else "The clarification questions are waiting for delivery to this topic.")
    if task.spec_url:
        fields.append(f"Recorded revision v{task.approved_revision}: {task.spec_commit}\n{task.spec_url}")
    elif task.state == "RECORDING_SPEC":
        if task.recording_candidate:
            fields.append(f"Recording revision v{task.approved_revision}. Checking commit {task.recording_candidate}.")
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
    return "\n".join(fields)
