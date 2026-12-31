"""Authorize one project release and recover only from durable provider evidence."""

import asyncio
import fcntl
import json
import logging
import subprocess
from dataclasses import replace
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy.exc import OperationalError

from . import automation, draft_runs, github_actions, rebase_git, release_controls as controls
from . import release_progress
from . import release_runs as journal
from . import release_targets as targets
from . import release_versioning as versioning
from .catalog import CatalogUnavailable, load_catalog, project_url
from .deployments import Deployments, Run
from .git_providers import merge_token, provider_for
from .git_transport import WorkspaceError
from .git_urls import Host, Repository
from .interfaces import Blocked, Failure, ProviderError, PullState, full_sha
from .revision_labels import label, labels, short
from .status import checkpoint, retrying

log = logging.getLogger(__name__)
STALE = "Release unavailable or changed. Open /details for a fresh preview."
UNKNOWN = "Ask an operator to reconcile the PR and CI before taking further action. Do not retry."
RETRY = "Use /details to review a new attempt."
TAG_WAIT_SECONDS = 300


async def lookup(store, topic, *, alias=None, selection=None, attempt=None):
    async with store.engine.connect() as conn:
        task_id = (await conn.exec_driver_sql(
            "SELECT id FROM tasks WHERE chat_id=? AND thread_id=? AND (? OR state='IMPLEMENTED')",
            (topic.chat_id, topic.thread_id, attempt is not None)
        )).scalar_one_or_none()
        if attempt is None and await journal.discard_accepted(conn, task_id):
            raise Blocked("Artifact discard was already accepted for this task.")
        for p in await journal.published(conn, task_id):
            if (p.alias == alias or str(p.selection) == selection) and (
                    (attempt is None and p.state in ("PENDING", "FAILED")) or
                    (attempt is not None and p.attempt_id == attempt)):
                if p.broken:
                    raise Blocked("Rebase verification history is inconsistent.")
                version = await journal.generation(conn, journal.service(p.repository))
                if attempt is None and version is None:
                    raise Blocked("A rebase, release or rollback is active or unresolved for this service. "
                                  "Wait for completion or ask an operator to reconcile it.")
                return p, version
        if selection and (await conn.exec_driver_sql("""
            SELECT 1 FROM publications p JOIN publication_batches b USING(task_id)
            WHERE p.task_id=? AND p.rowid=? AND (b.approval IS NULL OR b.approval='' OR p.approval IS NOT b.approval)
        """, (task_id, selection))).first():
            raise Blocked("Missing or inconsistent approval. Ask an operator to verify the publication.")
    raise Blocked("No eligible publication. Check approval, verification and release status.")


async def adapters(settings, project):
    repo = Repository.parse(project.repository)
    catalog = await asyncio.to_thread(load_catalog, settings, fresh=True)
    entry = catalog.get(project.alias, {})
    url = project_url(entry)
    try:
        if url and Repository.parse(url) == repo:
            versioning.check_proxy(project.alias, repo, entry)
            api = provider_for(repo, settings)
            api.catalog_entry = entry
            return api, Deployments(repo, settings)
    except ValueError:
        pass
    raise Blocked("Restore the registered repository in the catalog.")


async def inspect(api, project, *, discover=False):
    """Only an explicitly discovered open PR can introduce a different head or number."""
    selected = await api.find_pull_request(project.source, "master", open_only=True) if discover else None
    number = selected.number if selected else project.pr_number
    url = selected.url if selected else project.pr_url
    live = await api.inspect_pull(number)
    pr = live.pr
    if discover and not selected and pr.state != PullState.MERGED:
        raise Blocked(f"Open a pull request from {project.source} to master, then retry from /details.")
    if pr.repository != Repository.parse(project.repository) or pr.url != url or pr.number != number:
        raise Blocked("The PR identity changed. Check the registered repository and PR.")
    if pr.source != project.source:
        raise Blocked("The PR source changed. Restore the registered task branch.")
    if pr.target != "master":
        raise Blocked("The PR no longer targets master. Restore the destination before retrying.")
    if not full_sha(pr.sha) or not full_sha(live.master):
        raise Blocked("Missing or invalid source or master revision.")
    if pr.number == project.pr_number and pr.url != project.pr_url:
        raise Blocked("The recorded PR URL changed. Check the repository and PR.")
    if selected:
        if pr.state != PullState.OPEN or pr.sha != selected.sha:
            raise Blocked("The selected PR changed during lookup. Open /details for a fresh preview.")
    elif pr.sha != project.sha:
        raise Blocked(f"The PR source changed. Verified: {project.sha}\nPR: {pr.sha}\nReview the new head.")
    return live


async def prove(api, live, master=None):
    if live.pr.state != PullState.MERGED or not live.merge:
        raise Blocked("The PR merge is unconfirmed.")
    parents = await api.parents(live.merge)
    if (len(parents) != 2 or parents[1] != live.pr.sha or (master and parents[0] != master)
            or not await api.ancestor(live.merge, live.master)):
        raise Blocked("Cannot prove the verified merge and its parents on master.")
    return parents[0]


async def source_tip(api, source):
    try:
        return (await asyncio.to_thread(api.resolve_branch, source)).sha
    except WorkspaceError as exc:
        raise Blocked(f"Cannot confirm {source} through Git. {exc}") from None


async def rebase_needed(settings, project):
    try:
        async with asyncio.timeout(6):
            api, _ = await adapters(settings, project)
            live = await inspect(api, project, discover=True)
            if live.pr.state != PullState.OPEN or live.draft:
                return False
            head, master = await asyncio.gather(source_tip(api, live.pr.source), source_tip(api, "master"))
            return (head == live.pr.sha and master == live.master and
                    not await api.ancestor(live.master, live.pr.sha))
    except (Blocked, CatalogUnavailable, ProviderError, OSError, TimeoutError, ValueError):
        return False


def classify(repository, task, head, master, settings):
    with TemporaryDirectory(prefix="harn-release-preview-") as directory:
        row = SimpleNamespace(task_id=task, head=head, master=master, token=uuid4().hex)
        _, context = rebase_git.replay(Path(directory), row, Repository.parse(repository), (), settings=settings)
        return context["digest"] if context else "clean"


def release_policy(api, repo):
    return versioning.resolve(repo, getattr(api, "catalog_entry", {}))


def version_status(data):
    plan = data.get("versioning")
    if not plan:
        return "Release versioning is not configured for this project."
    if not plan.get("version"):
        return "Historical unversioned release; no tag is required."
    if plan.get("previous"):
        return f"Version: {plan['previous']} → {plan['version']}\nExpected tag: {plan['tag']}"
    tag = f" · Expected tag: {plan['tag']}" if plan["tag"] else ""
    return f"Release version: {plan['version']}{tag}"


async def proposal(settings, project, *, standalone=False, waiting=False, preview=False, prepared=False,
                   selected=None, choose=False):
    api, ci = await adapters(settings, project)
    original = getattr(project, "original_pr", None)
    discover = not project.candidate and not project.merge_sha
    live = await inspect(api, project, discover=discover and not original)
    pr = live.pr
    external = pr.sha != project.sha
    replacement = pr.number != project.pr_number
    plan = None
    saved = getattr(project, "release_versioning", None)
    policy = None if standalone or (project.candidate and not saved) else release_policy(api, pr.repository)
    evidence = getattr(project, "release_evidence", "")
    supplement = None
    if original:
        if standalone or policy not in versioning.BITBUCKET_POLICIES:
            raise Blocked("A prepared release requires its original version policy and verified branch.")
        prepared = True
        if pr.state == PullState.OPEN and live.master != original["base"]:
            raise Blocked("Master changed after preparation of the release PR. Review the saved release branch.")
    if pr.state == PullState.OPEN:
        if not discover:
            raise Blocked("The saved deployment requires a merged PR. Check the previous deployment.")
        if live.draft:
            raise Blocked("This PR is a draft. Mark it ready for review.")
        if not full_sha(live.destination):
            raise Blocked("Missing or invalid PR destination revision. Check the provider.")
        for branch, expected in (("master", live.master), (pr.source, pr.sha)):
            tip = await source_tip(api, branch)
            if not full_sha(tip):
                raise Blocked(f"Git did not return a valid revision for {branch}. Check remote access.")
            if tip != expected:
                provider = "GitHub" if pr.repository.host == Host.GITHUB else "Bitbucket"
                label = "PR" if external else "PR and verified head"
                if branch == "master":
                    label = f"{provider} API"
                raise Blocked(f"The {branch} branch revisions disagree.\nGit: {tip}\n{label}: {expected}\n"
                              "Wait for the revisions to match.", stage="Checking remote branches")
        if not live.current_base and not await api.ancestor(live.destination, live.master):
            raise Blocked(f"PR destination {live.destination} is not an ancestor of master {live.master}. "
                          "Check for rewritten history.")
        if preview and (standalone or external):
            current, counts = await api.compare(live.master, pr.sha, counts=True)
            live = replace(live, counts=counts)
        else:
            current = await api.ancestor(live.master, pr.sha)
        if policy:
            plan = await asyncio.to_thread(versioning.read_plan, pr.repository, policy, live.master,
                                           evidence, settings=settings)
        if not standalone:
            if current and not external and not waiting and (not policy or prepared):
                if not live.current_base:
                    raise Blocked(f"Wait for the PR destination {live.destination} to refresh to master {live.master} before merge.")
                if live.conflict:
                    raise Blocked("The PR has merge conflicts. Review the branch before retrying.")
                if not live.ready and not github_actions.supported(project.repository):
                    raise Blocked("PR is not ready. Check conflicts, branch protection and required checks.")
            if pr.repository.host == Host.GITHUB:
                merge_token(settings)
        needs_update = not current or external or replacement or (plan is not None and not prepared)
        action = "rebase" if standalone else ("update" if needs_update else "merge")
        candidate = None
    else:
        if standalone:
            raise Blocked("Only an open PR can be rebased.")
        if pr.state == PullState.CLOSED:
            raise Blocked("PR closed without merge.")
        parent = await prove(api, live, original["base"] if original else None)
        plan = None
        if saved and project.candidate:
            if saved["policy"] != policy:
                raise Blocked("The saved release versioning policy changed. Restore it before retrying.")
            plan = saved
        elif policy:
            plan = await asyncio.to_thread(versioning.read_plan, pr.repository, policy, live.master, evidence,
                                           merge=live.merge, parent=parent, settings=settings)
            if policy in versioning.BITBUCKET_POLICIES and not plan:
                if original:
                    raise Blocked("The prepared release merge lost its version advance.")
                plan = await asyncio.to_thread(versioning.read_plan, pr.repository, policy, live.master, evidence,
                                               settings=settings)
                name = {versioning.WS2_POLICY: "ws2", versioning.PROXY_POLICY: "reverse-proxy"}.get(policy, "personal_site")
                supplement = dict(source=f"ai/release-task-{project.task_id}",
                                  title=f"Release {name} {plan['version']}")
            plan = plan or {"policy": policy}
        action = "retry" if project.candidate else "manual"
        candidate = project.candidate or (live.merge if plan and plan.get("tag") else live.master)
        if supplement:
            action, candidate = "update", None
        if project.candidate and (project.merge_sha != live.merge
                                  or not await api.ancestor(live.merge, candidate)
                                  or not await api.ancestor(candidate, live.master)):
            raise Blocked("The saved deployment commit is no longer eligible.")
    staging, included = None, True
    versioning.validate_completion(pr.repository, plan)
    if policy in versioning.BITBUCKET_POLICIES and action in ("merge", "update"):
        if await asyncio.to_thread(versioning.tag_target, pr.repository, plan["tag"], settings) is not None:
            raise Blocked(f"Expected tag {plan['tag']} is already in use. Review the version plan.")
    if action == "merge" and live.current_base and github_actions.supported(project.repository):
        if live.conflict:
            raise Blocked("The PR has merge conflicts. Review the branch before retrying.")
        runs = await github_actions.current(api, live)
        if not await github_actions.evaluate(api, live, runs):
            if not waiting:
                raise Blocked("GitHub Actions checks are pending for this PR.")
            live = replace(live, ready=False)
        elif not live.ready and (not waiting or live.merge_state == "blocked"):
            raise Blocked("GitHub Actions passed. Review branch protection and merge restrictions.")
    if versioning.requires_ci(pr.repository, plan):
        if (action == "merge" and live.ready and live.current_base
                and not await api.release_version_passed(live)):
            if not waiting:
                raise Blocked("Check release version or required CI has not passed for the current head and master.")
            live = replace(live, ready=False)
    if not standalone and not versioning.tag_completion(plan):
        if action == "merge" and pr.repository.host == Host.GITHUB:
            await ci.verified_workflow(pr.sha)
        active = versioning.environments(pr.repository, getattr(api, "catalog_entry", {}))
        prior = json.loads(project.rollout) if project.candidate and getattr(project, "rollout", None) else {}
        names = targets.selection(active, list(prior) if prior else selected)
        choosing = choose and active != ("staging",) and not project.candidate
        rollout = {}
        for name in names if not choosing else ():
            if prior.get(name, {}).get("state") == "RELEASED":
                rollout[name] = prior[name]
                continue
            scoped = ci if name == "staging" else ci.for_environment(name)
            baseline = await scoped.preflight(live.master if supplement else candidate or pr.sha)
            if name == "staging":
                staging = baseline
            else:
                rollout[name] = dict(state="PENDING", baseline=baseline)
            safe = await api.ancestor(baseline["sha"], candidate or live.master)
            if not candidate and not safe:
                safe = await api.ancestor(baseline["sha"], pr.sha)
            included = included and safe
    else:
        rollout, choosing = {}, False
    snapshot = dict(action=action, task=project.task_id, alias=project.alias, repository=project.repository,
                    url=pr.url, number=pr.number,
                    source=pr.source, head=project.sha, master=live.master, target=pr.target, merge=live.merge,
                    candidate=candidate, staging=staging, warning=not included)
    if choosing:
        snapshot.update(active=list(active), selected=names)
    elif rollout:
        snapshot["targets"] = rollout
    if plan:
        snapshot["versioning"] = plan
    if original:
        snapshot["original_pr"] = original
    if supplement:
        snapshot.update(supplement=supplement, approval=project.approval, current=True)
    if pr.state == PullState.OPEN:
        snapshot.update(approval=project.approval, current=current)
        if external:
            snapshot["external_head"] = pr.sha
        if replacement:
            snapshot["previous_pr"] = dict(number=project.pr_number, url=project.pr_url)
        if preview and not current:
            try:
                snapshot["replay"] = await asyncio.to_thread(classify, project.repository, project.task_id, pr.sha,
                                                              live.master, settings)
            except (Blocked, WorkspaceError, OSError, subprocess.SubprocessError):
                snapshot["replay"] = "unavailable"
    return snapshot, api, live


async def describe(data, settings, live=None):
    older = live and live.pr.state == PullState.OPEN and not live.current_base
    staging = data["staging"]["sha"] if data["staging"] else None
    external = data.get("external_head")
    previous = data.get("previous_pr")
    standalone = data["action"] == "rebase"
    shas = (data["head"], external, data["master"], staging, data["candidate"], live.destination if older else None)
    rollout = data.get("targets", {})
    shas += tuple(item["baseline"]["sha"] for item in rollout.values())
    revisions = await labels(settings, data["repository"], (sha for sha in shas if sha))
    title = "Confirm rebase" if standalone else "Confirm release"
    if data.get("supplement"):
        title = "Prepare release PR"
    text = f"{title}\n\nTask: #{data['task']}\nService: {data['alias']}\n"
    tagged = versioning.tag_completion(data.get("versioning"))
    if rollout:
        text = f"Release · {data['alias']} · {data['versioning']['tag']}\n{version_status(data)}\n"
        for name, item in rollout.items():
            if item["state"] == "RELEASED":
                text += f"✅ {name} · Already deployed\n"
            else:
                text += f"Current {name}: {revisions[item['baseline']['sha']]}\n"
        deployments = [f"Deploy {name}" for name, item in rollout.items() if item["state"] != "RELEASED"]
    elif tagged:
        text = f"Release · {data['alias']}\n{version_status(data)}\n\nTask: #{data['task']}\n"
    elif not standalone:
        text += f"Environment: staging\n{version_status(data)}\n"
    if data.get("supplement"):
        return (text + f"Original PR: #{data['number']} · Merged {data['url']}\n"
                f"Preparing {data['supplement']['title']} from {short(data['master'])}.\n"
                "Confirm merge and deployment after verification and CI pass.")
    warning = ("Deployment could remove changes from a selected environment." if rollout else
               "Deployment could remove changes from the current staging revision.")
    if original := data.get("original_pr"):
        text += f"Original PR: #{original['number']} · Merged {original['url']}\n"
        if data["action"] == "merge":
            text += f"Release PR: #{data['number']} · CI passed {data['url']}\n"
            text += f"Verified commit: {revisions[data['head']]}\nCurrent master: {revisions[data['master']]}\n"
            if rollout:
                text += "Merge into master → Verify release tag → " + " → ".join(deployments)
            else:
                text += "Merge, verify the exact tag and deploy this merge to staging."
            if data["warning"]:
                text += f"\n⚠️ {warning}"
            return text
    if previous:
        text += f"Previous PR: #{previous['number']} {previous['url']}\n"
    text += f"Pull request: #{data['number']} {data['url']}\nBranch: {data['source']} → master\n"
    if external:
        text += ("\n⚠️ Branch updated outside harn\n\n"
                 f"Previously verified: {revisions[data['head']]}\nCurrent branch: {revisions[external]}\n")
    else:
        text += f"Verified commit: {revisions[data['head']]}\n"
    text += f"Current master: {revisions[data['master']]}\n"
    if older:
        prefix = "Old dest" if standalone else "PR reports an older destination"
        text += f"{prefix}: {revisions[live.destination]}\n"
    if staging:
        text += f"Current staging: {revisions[staging]}\n"
    if standalone or external:
        if live and live.counts is not None:
            behind, ahead = live.counts
            text += f"{behind} behind / {ahead} ahead\n"
        elif standalone:
            text += "behind/ahead unavailable\n"
    text += "\n"
    if data["action"] in ("rebase", "update", "merge"):
        steps = []
        replay = data.get("replay")
        plan = data.get("versioning")
        if not data["current"]:
            if replay in (None, "unavailable"):
                return text + "Rebase required. The replay could not be checked safely. Refresh the preview after checking the task branch and master."
            if replay == "clean":
                text += "Rebase required. No conflicts detected for these revisions.\n\n"
                steps.append("Rebase onto master")
            else:
                label = "Resolve conflicts" if standalone else "Resolve conflicts and release"
                text += f"Rebase required. Conflicts detected. {label} starts Codex.\n\n"
                steps.append("Resolve the conflicts using the approved specification")
            if not plan:
                steps.extend(("Run saved tests", "Push the verified commit to the task branch"))
        elif external:
            text += "No rebase needed. The external head still needs verification.\n\n"
            if not plan:
                steps.extend(("Run saved tests", f"Mark {revisions[external]} as verified"))
        else:
            text += "No rebase needed.\n\n"
        if previous:
            steps.append(f"Use PR #{data['number']} for this task")
        conflict = not data["current"] and replay != "clean"
        if rollout:
            if data["action"] == "update":
                steps.extend(("Prepare version", "Verify changes", "Update pull request", "Wait for CI"))
            steps.extend(("Merge into master", "Verify release tag", *deployments))
        elif tagged:
            steps.extend(("Prepare version", "Verify changes", "Update pull request", "Wait for CI",
                          "Merge into master", "Verify release tag"))
        elif not standalone:
            if plan:
                steps.extend(("Prepare or reuse the release version", "Run saved tests on the exact candidate",
                              "Update the existing PR branch if the candidate changed"))
            steps.append("Merge into master after required checks pass")
            if plan and plan.get("tag"):
                steps.append("Wait for the expected tag on the merge commit")
            steps.append("Deploy the merge commit to staging")
        if steps:
            text += "Next steps\n" + "\n".join(f"{i}. {step}" for i, step in enumerate(steps, 1))
        if standalone:
            return text.rstrip() + "\n\nUse Release when ready to merge and deploy."
        if conflict:
            text += ("\n\nCodex may ask questions. After a verified update and passing release checks, "
                     "this confirmation continues release without another prompt.")
    elif tagged:
        text += f"Already merged. Verify release tag on {short(data['candidate'])}. No merge will occur."
    elif data["action"] == "retry":
        text += f"No rebase needed. Retry deployment of {revisions[data['candidate']]}. No merge will occur."
    else:
        if (data.get("versioning") or {}).get("tag"):
            text += f"Already merged. Deploy the proven merge {revisions[data['candidate']]} after its exact tag is verified. No merge will occur."
        else:
            later = ", including later changes" if data["candidate"] != data["merge"] else ""
            text += f"Already merged. No rebase needed. Deploy current master at {revisions[data['candidate']]}{later}. No merge will occur."
    if rollout and data["action"] in ("manual", "retry"):
        text += "\nVerify release tag → " + " → ".join(deployments)
    if data["warning"]:
        text += f"\n⚠️ {warning}"
    return text


def confirmation(token, standalone=False, data=None):
    replay = (data or {}).get("replay")
    current = standalone and data and data.get("current") and not (data.get("external_head") or data.get("previous_pr"))
    buttons = []
    if replay not in (None, "clean", "unavailable"):
        label, action = ("Resolve conflicts", "z") if standalone else ("Resolve conflicts and release", "v")
        buttons.append(dict(text=label, callback_data=f"rel:{action}:{token}"))
    elif replay != "unavailable" and not current:
        buttons.append(dict(text="Confirm rebase" if standalone else "Confirm release", callback_data=f"rel:c:{token}"))
    buttons.append(dict(text="Cancel", callback_data=f"rel:x:{token}"))
    return json.dumps(dict(inline_keyboard=[buttons]))


def compare(expected, observed):
    for field, label in (("master", "Master"), ("head", "Verified head"),
                         ("external_head", "Task branch"), ("number", "Pull request"), ("staging", "Staging"),
                         ("versioning", "Release version plan"),
                         ("approval", "Approval"), ("action", "Release plan"), ("candidate", "Deployment commit")):
        before, after = expected.get(field), observed.get(field)
        if before == after:
            continue
        if field == "staging" and before and after:
            if before["sha"] == after["sha"]:
                if before.get("branch") != after.get("branch"):
                    raise Blocked("Deployment branch changed. Review the CI configuration.")
                if before.get("config") != after.get("config"):
                    raise Blocked("Deployment workflow changed. Review the CI configuration.")
                raise Blocked("Staging deployment changed. Review the latest deployment.")
            before, after = before["sha"], after["sha"]
        if full_sha(before) and full_sha(after):
            reason = " (same short label)" if short(before) == short(after) else ""
            raise Blocked(f"{label} changed{reason}. Expected: {short(before)}\nObserved: {short(after)}\nReview the new revision.")
        raise Blocked(f"{label} changed. Review the latest task state.")
    if {key: value for key, value in observed.items() if key != "replay"} != {
        key: value for key, value in expected.items() if key != "replay"
    }:
        raise Blocked(STALE)


def diagnostic(exc):
    if isinstance(exc, Blocked):
        return str(exc)
    if isinstance(exc, CatalogUnavailable):
        return "The project catalog is unavailable. Check catalog access or wait for recovery."
    if isinstance(exc, ProviderError):
        remedy = {
            Failure.AMBIGUOUS: "Keep only one open PR from the task branch to master.",
            Failure.CREDENTIALS: "Ask an operator to configure provider credentials.",
            Failure.DENIED: "Ask an operator to check repository access.",
            Failure.THROTTLED: "Wait for the rate limit to reset.",
            Failure.TRANSPORT: "Wait for the provider to recover.",
        }.get(exc.kind, "Check the PR and provider status with an operator.")
        return f"{exc} {remedy}"
    return "Unexpected error. Ask an operator to inspect the task journal."


def selection_options(data):
    return {"selected": list(data["targets"])} if data.get("targets") else {}


async def callback(settings, store, message, action, key, *, click=None):
    if not message.is_allowed(settings.chat_id, settings.allowed_user_ids):
        return STALE
    try:
        if action in ("s", "b", "e0", "e1", "go"):
            previous = None
            if action in ("s", "b"):
                project, version = await lookup(store, message, selection=key)
                options = {"choose": True} if action == "s" else {}
                data, _, live = await proposal(settings, project, standalone=action == "b", preview=True, **options)
            else:
                previous = await journal.pending(store, message, key)
                if not previous:
                    raise Blocked(STALE)
                project, version = await lookup(store, message, alias=previous.alias)
                data = json.loads(previous.snapshot)
                if "selected" not in data or previous.generation != version:
                    raise Blocked(STALE)
                if action == "go":
                    fresh, _, live = await proposal(settings, project, preview=True, selected=data["selected"])
                    if list(fresh.get("targets", {})) != data["selected"]:
                        raise Blocked(STALE)
                    # Only the selected environments were inspected after Continue.
                    data.pop("active")
                    data.pop("selected")
                    data.update(targets=fresh["targets"], warning=fresh["warning"])
                    compare(data, fresh)
                    data = fresh
                else:
                    targets.toggle(data, int(action[1]))
            if "selected" in data:
                text = f"Release · {project.alias}\n\n{version_status(data)}\n\nSelect environments"
            else:
                text = await describe(data, settings, live)
            async with store.engine.begin() as conn:
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
                if await journal.generation(conn, journal.service(project.repository)) != version:
                    raise Blocked("Service reservation changed during preview. Review the latest status.")
                if previous and not await journal.consume_locked(conn, message, key, False):
                    raise Blocked(STALE)
                origin = previous.origin_update if previous else (click.update_id if click else None)
                token = await journal.save_preview(conn, message, project, version, data, origin_update=origin)
                if "selected" in data:
                    markup = targets.picker(token, data)
                    if previous and click:
                        await conn.exec_driver_sql("""
                            UPDATE release_messages SET markup=?,revision=revision+1,edit_at=COALESCE(edit_at,0)
                            WHERE chat_id=? AND message_id=?
                        """, (markup, click.chat_id, click.message_id))
                        await controls.finish(conn, click, text, notify=False)
                        return None
                elif data.get("supplement"):
                    if not await journal.consume_locked(conn, message, token, True):
                        raise Blocked(STALE)
                    markup = None
                elif data["action"] == "retry" and versioning.tag_completion(data.get("versioning")):
                    if not await journal.consume_locked(conn, message, token, True):
                        raise Blocked(STALE)
                    text = f"Checking {data['versioning']['tag']} on saved merge {short(data['merge'])}."
                    markup = None
                else:
                    markup = confirmation(token, action == "b", data)
                if click:
                    await controls.finish(conn, click, text, markup, notify=bool(markup or data.get("supplement")))
                else:
                    await conn.exec_driver_sql("""
                        INSERT INTO processed_updates(update_id,chat_id,thread_id,reply,markup) VALUES(?,?,?,?,?)
                    """, (message.update_id, message.chat_id, message.thread_id, text, markup))
            return None
        preview = await journal.pending(store, message, key)
        if action not in ("c", "z", "v", "x") or not preview:
            if click:
                raise Blocked("This confirmation expired or was already handled. Check the latest service status.")
            return STALE
        expected = json.loads(preview.snapshot)
        restore_project = None
        behind = False
        if action in ("c", "z", "v"):
            if "selected" in expected:
                raise Blocked(STALE)
            replay = expected.get("replay")
            if ((action in ("z", "v")) != (replay not in (None, "clean", "unavailable")) or replay == "unavailable"
                    or (action == "v" and expected["action"] != "update")
                    or (expected.get("current") is False and replay is None)
                    or (expected["action"] == "rebase" and expected.get("current")
                        and not (expected.get("external_head") or expected.get("previous_pr")))):
                raise Blocked("This action does not match the checked replay. Open a fresh preview.")
            project, version = await lookup(store, message, alias=preview.alias)
            if version != preview.generation:
                raise Blocked("The service reservation changed. Review the latest release status.")
            data, _, _ = await proposal(settings, project, standalone=expected["action"] == "rebase",
                                        **selection_options(expected))
            compare(expected, data)
        elif click:
            try:
                restore_project, restore_version = await lookup(store, message, alias=preview.alias)
                if not restore_project.candidate and not restore_project.merge_sha:
                    behind = await rebase_needed(settings, restore_project)
            except Blocked:
                pass
        async with store.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            if not await journal.consume_locked(conn, message, key, action != "x", release_conflicts=action == "v"):
                if click:
                    await controls.refuse(conn, click, "The confirmation is stale. Check the service reservation.")
                return STALE
            operation = "Rebase" if expected["action"] == "rebase" else "Release"
            text = (f"{operation} cancelled." if action == "x" else
                    f"{operation} requested. Follow progress here or in /details.")
            if click:
                markup = None
                if (restore_project and not await journal.discard_accepted(conn, restore_project.task_id)
                        and restore_version == await journal.generation(conn, journal.service(restore_project.repository))):
                    actions = journal.markup([restore_project], behind={restore_project.selection} if behind else set())
                    markup = await controls.restore(conn, click, preview, actions)
                await controls.finish(conn, click, text, markup, notify=action == "x" or operation == "Rebase")
            return text
    except OperationalError:
        raise
    except Exception as exc:
        if not click:
            if action in ("c", "z", "v"):
                await journal.consume(store, message, key, False)
            raise
        async with store.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            stage = exc.stage if isinstance(exc, Blocked) else None
            if isinstance(exc, CatalogUnavailable):
                stage = "Loading the project catalog"
            if stage:
                stage = ("Confirmation" if click.token else "Preview") + " · " + stage
            reason = diagnostic(exc)
            if not isinstance(exc, (Blocked, ProviderError, CatalogUnavailable)):
                reason += f" Reference: update {message.update_id}."
            if isinstance(exc, github_actions.Failed):
                from . import ci_recovery
                buttons = await ci_recovery.offer(conn, project, exc.evidence)
                if buttons:
                    await controls.finish(conn, click, ci_recovery.summary(project, exc.evidence),
                                          json.dumps(dict(inline_keyboard=buttons)))
                    return None
            await controls.refuse(conn, click, reason, stage)
        return None


async def refused(store, attempt, exc, revision):
    if exc.kind == Failure.UNCERTAIN:
        status = f" (HTTP {exc.status})" if exc.status else ""
        await journal.advance(store, attempt, "UNKNOWN", revision=revision,
                              reason=f"{exc.host} {exc.operation} outcome uncertain{status}. {UNKNOWN}")
    else:
        await journal.advance(store, attempt, "FAILED", revision=revision, reason=f"{diagnostic(exc)} {RETRY}")


def new_deployment(repo, deployment, staging):
    if repo.host == Host.GITHUB:
        return int(deployment) > int(staging["latest"])
    return deployment not in (staging["latest"], staging["current"])


async def plan_delivered(store, token):
    async with store.engine.connect() as conn:
        notice = (await conn.exec_driver_sql("""
            SELECT t.plan_sent,e.next_attempt_at FROM release_previews p
            LEFT JOIN release_tracks t USING(token)
            LEFT JOIN release_progress e ON e.task_id=p.task_id
            WHERE p.token=? AND p.automation_id IS NOT NULL
        """, (token,))).first()
    if notice and not notice.plan_sent:
        if notice.next_attempt_at is None:
            raise Blocked("The automatic version plan could not be delivered to the task topic.")
        return False
    return True


async def resume(settings, store, row):
    data = json.loads(row.snapshot)
    automatic = getattr(row, "automation_id", None)
    plan = data.get("versioning") or {}
    repo = Repository.parse(data["repository"])
    versioning.validate_completion(repo, plan)
    tagged = versioning.tag_completion(plan)
    rollout = targets.saved(row, data)
    name = targets.pending(rollout)
    baseline = rollout[name]["baseline"] if name else data.get("staging")
    if row.phase == "DEPLOYING":
        if tagged:
            raise Blocked("A tag release cannot enter deployment.")
        if not row.run_id:
            if repo == versioning.PROXY:
                run = await Deployments(repo, settings).recover_proxy(row.candidate, baseline)
                if run:
                    await journal.advance(store, row, "DEPLOYING", run=run, settings=settings)
                    return
            if row.state != "UNKNOWN":
                await journal.advance(store, row, "UNKNOWN", reason=UNKNOWN, settings=settings)
            return
        ci = Deployments(repo, settings)
        if name:
            ci = ci.for_environment(name)
        state, deployment = await ci.evidence(Run(row.run_id, row.run_url), row.candidate)
        if deployment and not new_deployment(repo, deployment, baseline):
            state = "UNKNOWN"
        if not state and row.phase_age > 3600 and not deployment:
            state = "UNKNOWN"
        if state or deployment:
            reason = {"FAILED": f"Deployment failed. {RETRY}", "UNKNOWN": UNKNOWN}.get(state)
            await journal.advance(store, row, state or row.state, deployment=deployment,
                                  reason=reason if state else row.reason, settings=settings)
        return
    project, _ = await lookup(store, row, alias=row.alias, attempt=row.id)
    if row.phase == "CONFIRMED":
        revision = await label(settings, data["repository"], row.candidate or data["head"])
        kwargs = {"prepared": True} if data.get("versioning") else {}
        fresh, api, live = await proposal(settings, project, **kwargs, **selection_options(data))
        compare(data, fresh)
        intent = await journal.advance(store, row, "MERGING")
        if not intent:
            return
        try:
            sha = await api.merge(live)
        except ProviderError as exc:
            await refused(store, intent, exc, revision)
        except Exception:
            await journal.advance(store, intent, "UNKNOWN", reason=UNKNOWN, revision=revision)
        else:
            if sha:
                await journal.advance(store, intent, "MERGING", merge=sha)
        return
    api, ci = await adapters(settings, project)
    tag = plan.get("tag")
    if name:
        active = versioning.environments(repo, getattr(api, "catalog_entry", {}))
        targets.selection(active, list(rollout))
        ci = ci.for_environment(name)
    if plan and release_policy(api, repo) != plan["policy"]:
        raise Blocked("The saved release versioning policy changed. Restore it before continuing.")
    live = await inspect(api, project)
    if project.repository != data["repository"]:
        raise Blocked(STALE)
    if (live.pr.url, live.pr.sha, live.pr.source) != (data["url"], data["head"], data["source"]):
        raise Blocked(STALE)
    merging = data["action"] == "merge"
    if row.phase == "MERGING" and live.pr.state == PullState.OPEN and row.age < 90:
        return  # Allow provider propagation and asynchronous merges.
    if row.phase == "MERGING" and live.pr.state == PullState.CLOSED:
        await journal.advance(store, row, "FAILED", settings=settings,
                              reason=f"PR closed without merging. Review its status. {RETRY}")
        return
    await prove(api, live, data["master"] if merging else None)
    if row.merge_sha and live.merge != row.merge_sha:
        raise Blocked("Merge response differs from the recorded PR.")
    if row.phase == "MERGING":
        await journal.advance(store, row, "MERGED", merge=live.merge, candidate=live.merge)
        return
    if (not merging and not tag and live.master != data["master"]) or not await api.ancestor(row.candidate, live.master):
        raise Blocked(STALE)
    if automatic and not tag and live.master != row.candidate:
        raise Blocked("Master changed after the merge. Review the deployment plan manually.")
    if (automatic and data["action"] == "manual" and plan.get("policy") in versioning.BITBUCKET_POLICIES
            and not await plan_delivered(store, row.token)):
        return
    if tag and not await tag_ready(store, row, repo, tag, settings):
        return
    if tagged:
        await journal.advance(store, row, "RELEASED", revision=short(row.merge_sha))
        return
    revision = await label(settings, data["repository"], row.candidate)
    expected = data
    if merging and repo.host == Host.GITHUB:
        # Only the workflow may change as part of this merge. Keep the confirmed staging history.
        digest = await ci.verified_workflow(data["head"], row.candidate)
        expected = dict(data, staging=dict(data["staging"], config=digest))
    observed = await ci.preflight(row.candidate)
    if name:
        if baseline != observed:
            raise Blocked(f"{name} deployment changed. Review the latest revision and configuration.")
    else:
        compare(expected, dict(data, task=row.task_id, staging=observed))
    if automatic and not await api.ancestor(baseline["sha"], row.candidate):
        raise Blocked("Deployment may remove staging changes. Review the deployment plan manually.")
    intent = await journal.advance(store, row, "DEPLOYING")
    if not intent:
        return
    try:
        run = await ci.dispatch(row.candidate, branch=baseline["branch"])
    except ProviderError as exc:
        await refused(store, intent, exc, revision)
    except Exception:
        await journal.advance(store, intent, "UNKNOWN", reason=UNKNOWN, revision=revision)
    else:
        await journal.advance(store, intent, "DEPLOYING", run=run, revision=revision)


async def tag_ready(store, row, repo, tag, settings):
    if not full_sha(row.merge_sha) or row.candidate != row.merge_sha:
        raise Blocked("The expected release tag is not bound to the proven merge.")
    evidence = "not visible"
    try:
        target = await asyncio.to_thread(versioning.tag_target, repo, tag, settings)
    except WorkspaceError as exc:
        evidence = f"unverifiable ({exc})"
    except (OSError, subprocess.SubprocessError, ValueError):
        evidence = "unverifiable"
    else:
        if target == row.merge_sha:
            return True
        if target is not None:
            raise Blocked(f"Expected tag {tag} on merge {row.merge_sha}, but it points to {target}. "
                          "Do not overwrite the tag. Ask a maintainer to reconcile it or use a new versioned release.")
    if row.phase_age >= TAG_WAIT_SECONDS:
        retry = ("Retry tag verification" if versioning.tag_completion(json.loads(row.snapshot).get("versioning"))
                 else "retry deployment")
        raise Blocked(f"Expected tag {tag} on merge {row.merge_sha} is {evidence}. "
                      "Check remote access and rerun the tagging workflow for the original merge if needed; "
                      f"then {retry} from /details. Do not merge again or tag a later commit.")
    await journal.waiting_for_tag(store, row, tag)
    return False


async def check(settings, store, row):
    try:
        reconciling = row.phase == "DEPLOYING" or (getattr(row, "automation_id", None) and row.phase == "MERGING")
        if row.user_id not in settings.allowed_user_ids and not reconciling:
            raise Blocked("Requester is no longer authorized.")
        await resume(settings, store, row)
    except github_actions.Failed as exc:
        await journal.advance(store, row, "FAILED", settings=settings, reason=str(exc), failure=exc.evidence)
    except OperationalError:
        raise
    except Exception as exc:
        if (row.phase == "MERGED" and isinstance(exc, ProviderError)
                and exc.kind in (Failure.TRANSPORT, Failure.THROTTLED) and row.phase_age < TAG_WAIT_SECONDS):
            plan = json.loads(row.snapshot).get("versioning")
            if versioning.tag_completion(plan) or (plan or {}).get("policy") in versioning.BITBUCKET_POLICIES:
                await journal.waiting_for_tag(store, row, plan["tag"])
                return
        if row.phase in ("CONFIRMED", "MERGED"):
            await journal.advance(store, row, "FAILED", settings=settings, reason=f"{diagnostic(exc)} {RETRY}")
        else:
            await journal.advance(store, row, "UNKNOWN", settings=settings, reason=f"{diagnostic(exc)} {UNKNOWN}")


def auto_plan(data):
    if data.get("supplement") and data["versioning"]["policy"] == versioning.PROXY_POLICY:
        raise Blocked("The merged PR kept VERSION. Confirm a separate verified version PR from /details.")
    proven_merge = (data["action"] == "manual"
                   and (data.get("versioning") or {}).get("policy") in versioning.BITBUCKET_POLICIES
                   and data.get("candidate") == data.get("merge") and full_sha(data.get("merge")))
    if ((data["action"] not in ("merge", "update") and not proven_merge)
            or data.get("external_head") or data.get("previous_pr")):
        raise Blocked("An external head, replacement PR, manual merge or deployment retry requires manual confirmation.")
    if data["warning"]:
        raise Blocked("This plan may remove staging changes. Review the staging warning manually.")
    if data["action"] == "update" and not data["current"] and data.get("replay") != "clean":
        raise Blocked("Replay is conflicting or inconclusive. Review the release plan manually.")


async def auto_event(conn, task_id, key, text):
    created = await conn.exec_driver_sql("""
        INSERT OR IGNORE INTO release_events(event_key,task_id,reply) VALUES (?,?,?)
    """, (key, task_id, f"Task #{task_id} · Automatic release\n{text}"))
    if created.rowcount and key.startswith("auto-blocked:"):
        await release_progress.schedule(conn, task_id)


async def awaiting_answer(conn, task_id):
    return await draft_runs.questions_pending(conn, task_id) or bool((await conn.exec_driver_sql("""
        SELECT 1 FROM rebases WHERE task_id=? AND phase='WAITING' LIMIT 1
    """, (task_id,))).first())


async def auto_admit(settings, store, task, project, grant):
    task_id, alias = task.id, project.alias
    blocker = f"auto-blocked:{task_id}:{alias}"
    async with store.engine.connect() as conn:
        if (await conn.exec_driver_sql("SELECT 1 FROM release_events WHERE event_key=?", (blocker,))).first():
            return
        version = await journal.generation(conn, journal.service(project.repository))
    if project.attempt_id or project.rebase or version is None:
        return await auto_check_and_admit(settings, store, task, project, grant, version, blocker)
    async with release_progress.automatic_preflight(store, task_id, alias) as started:
        if started:
            await auto_check_and_admit(settings, store, task, project, grant, version, blocker)


async def auto_check_and_admit(settings, store, task, project, grant, version, blocker):
    task_id, alias = task.id, project.alias
    reason = None
    if project.attempt_id or project.rebase:
        reason = "Existing release or rebase requires manual review."
    elif version is not None:
        try:
            if project.broken:
                raise Blocked("Verification history is inconsistent.")
            data, api, _ = await proposal(settings, project, preview=True)
            auto_plan(data)
            if data["action"] == "update" and not data["current"]:
                baselines = [item["baseline"] for item in data.get("targets", {}).values()]
                for baseline in baselines or [data["staging"]]:
                    if baseline and not await api.ancestor(baseline["sha"], data["master"]):
                        raise Blocked("Replay may remove staging changes. Review the staging warning manually.")
        except OperationalError:
            raise
        except Exception as exc:
            reason = diagnostic(exc)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        if (await automation.authorized(conn, task_id, settings) != grant
                or await awaiting_answer(conn, task_id) or await journal.discard_accepted(conn, task_id)):
            return
        current = next((p for p in await journal.published(conn, task_id) if p.alias == alias), None)
        if not current or current.state not in ("PENDING", "FAILED"):
            return
        if current.attempt_id != project.attempt_id or current.rebase != project.rebase:
            return
        if current.busy or version is None:
            owner = (await conn.exec_driver_sql("""
                SELECT p.task_id,p.alias,r.phase,a.state,b.state AS rollback
                FROM service_claims c LEFT JOIN release_previews p ON p.token=c.owner
                LEFT JOIN rebases r ON r.token=c.owner LEFT JOIN release_attempts a ON a.token=c.owner
                LEFT JOIN rollbacks b ON b.token=c.owner WHERE c.service=? AND c.owner IS NOT NULL
            """, (journal.service(current.repository),))).first()
            if not owner:
                return
            if owner.state == "UNKNOWN" or owner.phase == "UNKNOWN" or owner.rollback == "unknown":
                conflict = "The previous outcome is unknown. Ask an operator to reconcile it."
            elif owner.rollback:
                conflict = "A rollback is active. Wait for it to finish."
            elif (owner.task_id, owner.alias) == (task_id, alias) and (
                    owner.phase and owner.phase not in ("FAILED", "DONE", "CANCELLED")
                    or owner.state in ("MERGING", "MERGED", "DEPLOYING")):
                return
            elif owner.task_id and owner.task_id != task_id:
                conflict = f"Task #{owner.task_id} is using this project. Wait for it to finish."
            else:
                conflict = "A service operation is unresolved. Ask an operator to reconcile it."
            await auto_event(conn, task_id, f"auto-busy:{task_id}:{alias}", f"{alias}: {conflict}")
            return
        bound = ("task_id", "repository", "source", "sha", "approval", "pr_number", "pr_url", "implementation")
        if (any(getattr(current, field) != getattr(project, field) for field in bound)
                or await journal.generation(conn, journal.service(current.repository)) != version):
            reason = "The checked publication or service reservation changed."
        if reason:
            await auto_event(conn, task_id, blocker, f"{alias}: {reason} {RETRY}")
            return
        scope = SimpleNamespace(chat_id=task.chat_id, thread_id=task.thread_id, user_id=grant.user_id)
        token = await journal.save_preview(conn, scope, current, version, data, automation_id=grant.id)
        await journal.consume_locked(conn, scope, token, True)


async def check_automation(settings, store):
    await store.check_auto_approvals(settings)
    async with store.engine.connect() as conn:
        tasks = (await conn.exec_driver_sql("""
            SELECT t.id,t.chat_id,t.thread_id FROM task_topics t JOIN automation_grants g ON g.task_id=t.id
            WHERE t.chat_id=? AND t.state='IMPLEMENTED' AND NOT t.missing AND g.disabled_at IS NULL
        """, (settings.chat_id,))).all()
    for task in tasks:
        async with store.engine.connect() as conn:
            grant = await automation.authorized(conn, task.id, settings)
            if await awaiting_answer(conn, task.id) or await journal.discard_accepted(conn, task.id):
                continue
            projects = await journal.published(conn, task.id) if grant else []
        if not projects:
            async with store.engine.begin() as conn:
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
                if await automation.grant(conn, task.id):
                    await auto_event(conn, task.id, f"auto-ineligible:{task.id}",
                                     "No eligible publication or valid task authorization. Review /details.")
            continue
        await asyncio.gather(*(auto_admit(settings, store, task, project, grant) for project in projects
                               if project.state in ("PENDING", "FAILED")))


async def check_releases(settings, store):
    rows = await journal.active(store, settings.chat_id)

    async def drive(row):
        # Follow forward transitions in one poll. Each remote write has its own durable checkpoint.
        for _ in range(3):
            await check(settings, store, row)
            if row.phase not in ("CONFIRMED", "MERGING"):
                return
            current = await journal.active(store, settings.chat_id, row.token)
            if not current or current[0].state == "UNKNOWN" or current[0].phase == row.phase:
                return
            row = current[0]

    await asyncio.gather(*(drive(row) for row in rows))


async def run_releases(settings, store):
    path = settings.database_path
    with path.with_name(path.name + ".release.lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(1)
        while True:
            try:
                await check_releases(settings, store)
                await check_automation(settings, store)
            except OperationalError:
                retrying(15)
                log.warning("SQLite temporarily unavailable for release tracking")
            else:
                checkpoint()
            await asyncio.sleep(15)
