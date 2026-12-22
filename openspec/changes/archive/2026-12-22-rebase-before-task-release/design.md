# Design

## Context

`release_runs.published()` validates the whole publication against the original passing verification batch. It requires the published SHA, remote tip and implementation result to agree. Overwriting any one of these records would make the task ineligible. `task_releases.proposal()` currently rejects an open PR when `Inspection.ready` is false. That flag combines several conditions, including conflicts, and a clean PR can still lack recent master commits.

Existing release previews bind a member to a snapshot. Confirming a merge currently creates a release attempt immediately. Rebase needs its own recoverable work before that point. The release and rollback journals already share a repository-scoped reservation.

## Goals / Non-Goals

**Goals**

- Preserve proof from the original approval through every verified branch update to the deployed merge commit.
- Limit write authority to one project, PR, source revision and master revision, even across restarts.
- Keep decision waits independent of other services and of the development task state machine.

**Non-goals**

- No general branch editor, automatic requirements changes, test repair loop, PR creation or retargeting.
- No changes to initial publication, provider protections, deployment workflows or rollback selection.

## Decisions

### 1. Split ancestry checks from merge eligibility

Keep provider wire details in the two adapters. At selection and confirmation resolve the registered repository against the current catalog, inspect the saved PR number and URL, verify both repository identities and read the actual destination. For open PRs require `ai/task-<id> → master`, agreement between the PR head, Git ref and effective verified head H, and the exact current master SHA M. Use the provider ancestry operation to test whether M is an ancestor of H. Confirm the same graph in Git before replay. A lookup failure cannot imply divergence.

Check ancestry before the existing merge readiness gate. Separate a replayable conflict from draft status, failed or pending checks, and unavailable evidence. Keep release preflight for staging history, configuration, credentials and divergence warnings. Standalone Rebase needs no deployment access. Keep the existing merged-PR path ahead of any live source-ref requirement so deleted branches and earlier saved targets remain supported.

| Outcome | Confirmed Rebase | Confirmed Release |
| --- | --- | --- |
| H contains M | Report current and offer Release | Use existing protected merge flow |
| Clean replay | Verify, update PR, offer Release | Verify, update PR, recheck and continue automatically |
| Conflict at any commit | Resolve, verify, update PR, offer Release | Resolve, verify, update PR, obtain fresh confirmation |
| Decision needed | Wait for Reply or cancellation | Same, with automatic continuation disabled |
| Check fails | Stop and offer confirmed retry | Same, discard prior release consent |

### 2. Keep a separate SQLite journal

Add idempotent migrations through `Store.open`. Preserve the original publication query as the first eligibility check. For each valid publication, derive H by following confirmed updates in order from its original SHA. Each link must match the previous head, identity, approval, passing candidate check and remote confirmation. A broken or ambiguous chain blocks that project. With no updates the original SHA remains authoritative. Never infer a verified head from a live ref alone.

| Record | Durable evidence |
| --- | --- |
| Preview | Existing single-use token, requester, chat, topic, task, alias, service generation, action, PR identity, H, M, approval, applicable staging snapshot and warning |
| Rebase attempt | Unique preview token, mode, publication reference, prior update, H, M, isolated checkout ID, phase, candidate C, conflict flag, model, push intent, observed tips, safe reason and timestamps |
| Conflict turns | Attempt and round, replayed commit, paths and input digest, worker run and session IDs, result, question, delivered message ID, accepted update ID, answer, actor and time |
| Rebase checks | Attempt, alias, C, saved image and command, unique run ID, deadline, status, exit code, sanitized diagnostics and cleanup status |
| Events and handoff | Unique attempt and event keys, pending topic deliveries, confirmed update and optional linked release attempt with effective snapshot |

Consume the preview, reserve `service_claims` by canonical provider/repository/staging and insert work in one `BEGIN IMMEDIATE` transaction. Reuse the generation check across aliases, topics, tasks and rollbacks. Keep the claim while waiting, checking or reconciling. Release it on a definite stop, standalone completion or return to member review. For automatic continuation transfer ownership atomically without an unlocked interval. Use conditional phase transitions and unique run, answer, handoff and event keys to ignore duplicates. Never hold a database transaction during external work.

### 3. Replay in a disposable, recoverable checkout

Use an attempt directory on persistent storage outside the original task directory. Fetch the two exact registered refs using trusted transport, compare H and M, and replay the task commits onto M in an isolated checkout with no credentials or inherited Git configuration. Preserve the replay position, original objects and conflict state through pauses. Stop on unrelated history, lost changes, unexpected topology or an empty final diff that cannot support the open PR. Do not silently skip a conflicting commit.

On the first conflict persist a permanent conflict flag before starting Codex. Validate the approved archive in SQLite against the recorded revision, digest and specification commit. Give the worker a read-only copy of that approval, relevant project context, the base, upstream and replayed versions, and accepted decisions. Label the versions explicitly because rebase places upstream on Git's “ours” side. Reserve the existing forum model once and use the existing Responses proxy and shared agent slot. Use a separate attempt session so implementation history stays intact.

Return either a scoped resolution with summary or a structured question with options and recommendation. Give Codex only scratch output access. The orchestrator validates paths, file types, scope and resolved index entries, applies accepted edits and continues replay offline. Reject invalid output or a requested change to approved scope. The worker cannot push or access hosting credentials, upstream keys, SQLite, the Docker socket or other projects.

Queue each question transactionally and bind its delivered message ID to the attempt and round. Match a direct Reply by configured forum, topic, message and allowlisted personal sender. Record the first valid answer or requester cancellation atomically. Release the agent slot during waits. Recheck the snapshot before resuming. An answer provides context only. Keep `DONE` and route these replies independently of drafting and review.

### 4. Verify and update one ref

Validate a clean final checkout and M ancestry. Freeze full candidate SHA C. Reuse the verification runtime and scheduling limit with a separate journal and an explicit rebase source. The current runtime derives its source from the development workspace, which could contain the old head or have been deleted. Export only C into a fresh checkout volume and run the original `verification_projects` command and image in a clean container. Persist results before cleanup. A retry requires a new preview for the selected mode and fresh verification. Reuse a saved candidate only with identical validated inputs and retained conflict history.

Reuse the offline pack export and trusted bare repository validation in `publication_git.py`. Keep the ordinary publication push unchanged. A dedicated update operation derives the only allowed ref from the numeric task ID, validates full SHAs, rechecks authorization, claim, PR, H, M, approval and passing result, then journals push intent. Send only these arguments through the existing restricted transport, with the registered remote supplied by the orchestrator.

```text
git push --force-with-lease=refs/heads/ai/task-<id>:<H> <registered-remote> <C>:refs/heads/ai/task-<id>
```

Keep the existing GitHub file helper restrictions and Bitbucket transport. Never authenticate in a worker checkout. Confirm the remote ref and saved PR at C before advancing H. Keep the same PR and approved specification link.

### 5. Scope release consent to the observed transition

A confirmed release that requires replay authorizes exactly H → C on M for this attempt. Keep the original preview immutable. A clean, proven update can produce a derived merge snapshot linked to the original consent. Only the verified head substitution is authorized. Recompute access, PR identity, ancestry, staging, warnings and configuration. Wait for provider checks on C while still reserved. On failure, changed inputs or a bounded wait expiring, stop and report the next action. A conflict always ends automatic continuation. Queue a new requester-bound release preview for C when eligible, or offer Release for a fresh preview once checks permit.

Create the release attempt only at the merge handoff. Reuse protected merge, exact parent proof (M, effective head), deployment of the resulting full merge SHA and existing uncertain-write recovery. Deployment-only paths never enter replay.

### 6. Recover by phase

Start a rebase poller with the existing orchestrator loops. Persist each phase before launching work. Keep checks and Codex runs identifiable by durable run ID and recover their containers before scheduling replacements.

| Checkpoint | Recovery |
| --- | --- |
| Preparing or replaying | Validate the isolated checkout, saved inputs and replay position. Resume a proven checkpoint or fail safely before any push. |
| Resolving or awaiting Reply | Collect an existing run once, resume the saved session with accepted decisions or redeliver pending questions. Reject stale rounds. |
| Verifying | Collect the exact run or report interruption. A missing result cannot pass. |
| Push intent or unknown | Read only. Matching C on branch and PR proves the update. A definitive refusal ends the attempt. Old H alone, mismatched evidence or unavailable reads keep the service reserved pending reconciliation. |
| Updated or waiting for checks | Resume the recorded next action once. Revalidate before handoff. A linked release resumes from the release journal. |
| Terminal | Retry outstanding delivery and owned resource cleanup only. |

## Risks / Trade-offs

- **Master moves during push.** The lease protects only the task ref. Check M immediately before and after push and before merge. If C landed on an outdated base, preserve the verified update, report the drift and require fresh review. Never compensate with another forced write.
- **A remote response is lost.** Even a crash between intent and submission can require operator investigation. Keep the reservation and surface both SHAs, PR and read-only evidence in recovery guidance until the outcome is proven.
- **Model output can be wrong.** Limit edits to the conflict, verify independently and expose the resolution before release. A member can cancel an unresolved decision without rewriting history.

## Migration Plan

1. Back up SQLite, drain active writes and deploy the additive schema and compatible coordinator together. Invalidate outstanding legacy open-PR confirmations that lack the new authorization context. Resume previously submitted merges and deployments through their existing evidence paths.
2. Verify old publications through `/details` without backfilling synthetic attempts or replaying completion. Test with and without the original workspace.
3. Before downgrade, stop new actions and reconcile outstanding writes. Retain the database and update history. Older builds cannot interpret rewritten heads or reservations. Keep affected releases disabled until a compatible coordinator is restored. Never reset remote branches to match a backup.
