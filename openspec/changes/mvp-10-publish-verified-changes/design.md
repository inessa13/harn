# Design

## Context

MVP 8 leaves a durable verified implementation in `PUBLISHING` or completes a justified unchanged task. MVP 9 exposes repository identities, PR operations and approval permalinks. The existing offline inspector in `harn/inspect_checkouts.py` checks origin rewrites, branch, ancestry and cleanliness. Implementation workers can write repository metadata. See [the proposal](proposal.md).

## Goals / Non-Goals

Make each remote action recoverable from SQLite and observable through the original topic. Separate local Git inspection from credentialed publication. Publish a single task branch per changed repository. Merging, rewriting branches, updating existing PR descriptions and rolling back successful remote writes are outside this workflow.

## Decisions

### Consume the verified implementation once

Run an independent publication loop beside preparation, drafting, verification and specification recording. Claim work only while the task is `PUBLISHING`. In one SQLite transaction bind a publication batch to the task and verification request. Resolve the recorded revision by implementation ID, digest and confirmed specification SHA. Require exact coverage of registered aliases and passing current results for their saved heads. Derive changed projects by comparing each SHA to its base. Reject missing, mixed or empty publication inputs.

Add a `publications` journal keyed by task and alias with batch reference, provider, registered repository, source, saved target, verified SHA, specification permalink, phase, latest observed remote tip, failure details, PR number and URL. Keep the unchanged projects' evidence in the verification request. A unique batch per verified implementation and a conditional claim prevent parallel publishers. Persist intent before each network write, then commit observations in short transactions. SQLite transactions cannot encompass a remote write.

### Check the complete set before pushing

Reuse the offline inspector on every selected checkout, including unchanged projects. Compare results against the frozen registration, bases and verified SHAs. Reject extra or missing aliases, origin or push URL changes, wrong branches, uncommitted or untracked changes, non-descendant commits and mismatched heads. Finish this pass before any project write. Repeat the checks before a resumed push and preserve existing journal results if they fail.

Use a credential-free offline helper to export the verified commit objects. Import only validated objects into a fresh orchestrator-owned bare repository with hooks disabled and trusted Git configuration. Verify the expected commit and ancestry there. Run authenticated Git from that repository using the registered URL through the established transport helper. Running credentialed Git in the worker checkout would trust worker-controlled hooks, configuration and remotes. Push a literal full SHA with a single explicit refspec `<sha>:refs/heads/ai/task-<id>`. Never use `HEAD` as the source, a leading `+`, force options or a remote configured by the worker.

### Reconcile one project at a time

Process changed projects in registration order. Keep confirmed rows across failures. Use the following decisions on first execution, restart and accepted retry.

| Observation | Action |
| --- | --- |
| Remote ref lookup failed | Save a safe publication failure. A read error cannot establish branch absence. |
| Exact ref absent | Record push intent, perform an ordinary push and read the tip again even after transport failure. |
| Tip equals the verified SHA | Skip any further push and query the provider by repository, source and saved target. |
| Tip differs | Stop with the expected and actual SHAs, leaving all existing remote work intact. |
| One matching open PR | Verify the source SHA, target and exact approved commit link. Save the provider, number and URL. |
| Complete lookup confirms absence | Record create intent, submit one PR with the saved permalink and validate the result. |
| Create may have succeeded | Reconcile the branch and repeat lookup with bounded backoff. If unresolved, preserve uncertainty and fail with retry guidance. |
| Multiple, terminal or inconsistent matches | Stop with a diagnostic and preserve the evidence for inspection. |

After a restart, reconcile any outstanding intent before deciding on another write. On retry after an unknown create, require a fresh successful search confirming absence after the visibility delay before another POST. Keep the same operation identity. Recheck confirmed rows against the saved remote SHA and PR identity when recovering partial work. Never silently replace a previously confirmed PR. A confirmed row that still matches needs no write.

### Deliver durable outcomes

On failure, commit `FAILED` with stage `PUBLISHING`, alias, operation, safe diagnostic and a pending notice containing all known links in the same transaction. Dispatch immediately and retry failed delivery independently. Consume the eligible failure once in the command transaction. Resume the journal without rescheduling verification or Codex. When all changed aliases have confirmed results, atomically enter `DONE` and enqueue one summary keyed by the batch. Include the verification results for unchanged aliases too. Use saved data for `/status` and `/details`.

### Test the adapter boundaries

Keep task transitions and retry decisions in core handlers using plain events and results. Extract the runtime contract from the Docker-backed `RuntimeRunner`. Route aiogram delivery and buttons through `ChatNotifier`, task state and history through `TaskTracker` backed by the existing store, and provider data and PRs through `GitProvider`. Keep run and publication journals separate while sharing transactions with task updates and pending notifications. Wire concrete adapters at startup. Use fake adapters to replay the same sequence for both providers and check that core modules do not depend on SDK types. Duplicating the transition logic in each adapter would make restart behavior provider-dependent.

## Risks / Trade-offs

- A remote branch can change between lookup and push → serialize harn writes, check immediately before and after push and reserve the task branch namespace for harn on staging. Ordinary Git pushes cannot provide an atomic create-only guarantee against an external fast-forward race.
- An API response may arrive after a timeout → preserve the intent, reconcile by exact tuple and stop on ambiguous evidence. Never blindly repeat a POST.
- A completed PR can outlive a local rollback → retain the journal and reconcile remote state before restarting publication.

## Migration Plan

Back up SQLite and workspaces. Verify Git push and API access on disposable repositories and inventory waiting `PUBLISHING` tasks before enabling the new loop. Apply additive, idempotent batch and journal migrations. Consume existing verified handoffs automatically on startup. Leave pre-upgrade `VERIFYING` tasks under the MVP 8 topic retry rule and leave `DONE` tasks untouched.

For rollback, stop the publisher, retain the latest journal and pending notices and run the prior release with publishing disabled. Do not delete remote branches or PRs. Reconcile any outstanding pushes or PRs on forward recovery before allowing new writes.
