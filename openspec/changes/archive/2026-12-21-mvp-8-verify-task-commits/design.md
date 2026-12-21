# Design

## Context

`DraftQueue.save_result` in `harn/draft_runs.py` already stores `implementation_heads`, the report and a `draft_events` notice with the transition to `VERIFYING`. `project_bases` holds the prepared settings. Commits can exist only in the local checkouts. The current `RuntimeRunner` in `harn/drafting.py` uses the Docker SDK and performs Git inspection offline. See [the proposal](proposal.md) and [verification scenarios](specs/task-verification/spec.md).

## Goals / Non-Goals

Keep check evidence reproducible from saved inputs and allow recovery at project granularity. Preserve the shared drafting and implementation slot for Codex. Verification needs no agent, model choice or publication credentials. Publishing changed tasks belongs to MVP 10.

## Decisions

### Bind work to an implementation run

Add an idempotent SQLite migration alongside the current queue migrations. Use a verification request keyed by implementation run ID with task ID, recorded revision, digest, specification SHA and state. Snapshot the prepared alias set, bases, final heads, images and commands in child records. Create these with the existing handoff in one transaction. Persist a unique current request per task and retain older attempts as history. Scanning all `VERIFYING` rows at startup would silently launch old tasks.

Use a separate `verification_runs` journal keyed by `run_id` with request, alias, SHA, attempt, phase, deadline, exit code, stdout/stderr log, failure kind, safe reason and cleanup status. Enforce one active attempt per request and alias. Process projects sequentially in registration order on the single host. A check failure pauses the sequence. Successful completion advances only when the saved set equals the registration and every current result matches. Use that request as the durable input for MVP 10, including when its publisher has yet to be installed.

### Prepare a fresh, isolated checkout

Use a trusted offline helper with the selected local repository mounted read-only. Transfer Git objects into a new per-run volume without hardlinks, alternates, hooks or inherited local configuration. Check out the exact detached commit and verify its SHA and cleanliness. Cloning from the provider alone would omit unpublished commits. Keep the helper separate from the project image so verification images need no Git installation.

Run the saved command via `/bin/sh -c` in the checkout root with the saved image, overriding its entrypoint. Document shell and dependency requirements. Give the check writable scratch space and dependency network access isolated from the model proxy. Pass no service environment, secrets, workspace mounts or socket. Keep Docker operations behind the runtime interface. Apply a deadline and resource limits and persist a diagnostic if setup fails.

### Recover using persisted identity

Reserve a run and deterministic container and volume names before creation. Inspect by ID and ownership labels before creating anything. Record launch intent before starting the created container with automatic removal disabled. Recover an unstarted container by starting it once, a running one by monitoring its original deadline and an exited one by collecting status and logs. A missing container after launch intent is a failure. Distinguish a daemon outage from confirmed loss. Never restart an exited check to retrieve its result.

Commit the outcome, next work or terminal decision, failure information and uniquely keyed pending notice under an active-run guard. Retry removal of owned containers and volumes only after that commit. Route delivery through the persistent Telegram sender. A crash after commit can repeat cleanup or delivery without reapplying the result.

### Route retries by failure evidence

Use the runtime outcome and command exit status. A completed check returning zero passes. A valid test failure returns to implementation on retry. Image, checkout, transport, dependency network, timeout, OOM, launch and result collection errors resume verification. For commands combining setup and tests, document an explicit temporary-failure exit convention (75) for infrastructure errors. Treat ordinary nonzero test exits as defects unless runtime or setup evidence identifies infrastructure. Avoid inferring a pass or retry route from arbitrary log prose.

In the existing command transaction, consume one eligible failure, clear its active diagnostic and queue the selected operation. Infrastructure retries allocate a new attempt on the same request. Defect retries link the failed run to the implementation input, expose the sanitized log as untrusted diagnostic data and resume the saved thread with its recorded approval and working change intact. Use the existing clarification flow for requirement changes. A new implementation always gets a fresh request covering every alias, even when a previous SHA repeats.

## Risks / Trade-offs

- Large or sensitive logs → capture output with redaction, persist truncation markers if limits are reached and keep raw output out of Telegram. Make the retained error log available to the resumed worker.
- Incorrectly classified setup errors → document the exit convention and exercise a failed dependency download separately from a failing test.
- Stale evidence after a repair → condition transitions on task state, implementation ID and active attempt. Reject missing or inconsistent saved inputs.

## Migration Plan

Back up SQLite and the matching workspaces before the future rollout. Create the new tables and indexes without synthesizing successful checks. For existing `VERIFYING` rows with no request, expose a topic `/retry` that locates the latest completed implementation for the recorded approval and validates its full head set. Never fall back to an older result. Exercise #3 and #4 separately on staging. All new handoffs schedule automatically.

For rollback, stop dispatch and reconcile or preserve outstanding containers and their volume IDs. Keep additive data for a forward restart. If restoring a backup, restore its workspaces with it and account for any attempts started since the backup.
