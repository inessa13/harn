# Design

## Context

`publication_runs.outcome` commits `DONE`, verification details and PR links together. The `publications` rows retain the verified SHA, original target and PR identity even after workspace cleanup. `tasks.projects` records every registered alias and URL. The companion selfmeta change `use-master-for-task-branches` changes new bases only.

`releases.py` currently browses the full catalog. `rollback_runs.py` already saves confirmations and polls known runs, but its exclusion check only considers other rollbacks. `Deployments.result` reports CI completion. The existing harn workflow records the actual application SHA and run URL in staging deployment data.

## Goals / Non-Goals

Keep release decisions in the core and wire formats in adapters. Use SQLite and existing delivery and polling infrastructure. Keep the team's decision to merge explicit. No batch merge, new task stage, automatic promotion, production target, CI provisioning or global subscription to deployment events is needed.

## Decisions

### 1. Derive eligibility from durable publication evidence

Join completed publication batches and confirmed rows to passing verification and registered repositories. Count each published change once. A missing release row means `PENDING`. This gives older tasks the same `/details` actions without replaying the publication outbox or scanning remote PRs at startup. A task with no published changes has no release controls or completion event.

Add optional keyboard markup to publication delivery and render progress from saved attempts in `/status` and `/details`. Keep these commands usable offline. Resolve `/releases` scope by chat and thread before any project API call, including callbacks for pages and history buttons. In task topics compare registration aliases and canonical repository identities with available entries. Show missing or reassigned projects as unavailable. Filtering after fetching would query unrelated repositories. Keep standalone `/rollback` access unchanged.

### 2. Bind one preview to one operation

Use an opaque callback token referencing a durable preview. Store initiator, forum, thread, task, alias, canonical repository, PR, source and verified head, live target and master tip, action, deployment candidate when known, staging current and latest IDs and states, deployment configuration identity and attempt generation. Use full SHAs internally. Shorten only display values.

On selection and confirmation, check the personal allowlist and topic, publication evidence, provider state, active operations and deployment prerequisites. Require an accessible compatible workflow or pipeline and staging reporting, using the existing unconfigured-history behavior. Distinguish denied reads from missing configuration. For an open PR compare the current staging revision with the ancestry of both prospective parents. For deployment only compare with the selected commit. Warn before confirmation if work might be lost. Reject changes to the snapshot and require a fresh preview. Cancellation consumes only the requester's preview.

### 3. Choose the revision from provider evidence

| Action | Evidence | Application SHA |
| --- | --- | --- |
| Merge and deploy | Same-repository open PR from the verified task head to `master`, mergeable under provider rules | New merge commit with the approved master tip and verified head as parents |
| Deploy a manual merge | Recorded PR number, matching verified head, provider-confirmed merge and verified ancestry in current `master` | Current `master` tip shown in the preview |
| Retry deployment | Confirmed merge and prior deployment candidate still reachable on `master`, definite dispatch or deployment failure | Previously selected SHA, with fresh confirmation |

Read by PR number even if its original destination changed, as in task 8. Validate the recorded source using PR evidence if the branch was deleted. Never silently retarget an open PR. Require proof of the verified head and merge in master history. A squash or rewritten history without that evidence requires operator review. Use trusted provider data or a fresh isolated Git fetch for ancestry. Avoid relying on a mutable worker checkout.

The orchestrator uses a dedicated [GitHub merge request](https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request) with `merge_method=merge` and `sha` equal to the verified head. Restrict the file credential (`HARN_GITHUB_GIT_TOKEN_PATH`, `Contents: write`) to its existing Git use and this one PUT constructed from validated repository and PR identifiers. Keep `HARN_GITHUB_TOKEN` for all other GitHub API calls. Preserve fixed origins, disabled redirects, no credential fallback and sanitized failures. Keep credentials and raw responses out of workspaces, workers, verification containers, proxy, logs, SQLite diagnostics and Telegram.

Use the [Bitbucket Cloud merge endpoint](https://developer.atlassian.com/cloud/bitbucket/rest/api-group-pullrequests/#api-repositories-workspace-repo-slug-pullrequests-pull-request-id-merge-post) with `merge_strategy=merge_commit` and existing PR read/write permissions. Follow a pending result by reading provider state. Recheck both providers immediately before submission and verify both parents, PR state and master ancestry afterward. A provider may accept a concurrent branch change between reads, especially without an atomic head condition. Report any mismatch and stop before dispatch. Never weaken protections to resolve a refusal.

### 4. Journal write intent and share exclusion with rollback

Keep append-only attempt history per task and alias, updating the active attempt's phase and evidence in place. Record the preview snapshot, attempt ID, provider operation reference, timestamps, merge and deployment SHAs, CI run ID and URL, deployment ID and safe outcome. In one SQLite write transaction consume the preview, check generation, claim a unique `(provider, repository, environment)` slot shared with rollback and save the attempt. Invalidate competing previews. Revalidate immediately before writes, outside database transactions.

| Durable checkpoint | Recovery |
| --- | --- |
| `MERGING` recorded before sending | Inspect PR and commit graph. Continue only after the exact result is proven. |
| `MERGED` with no dispatch intent | Recheck eligibility, staging snapshot and the saved candidate. Resume the confirmed action if still valid. |
| `DEPLOYING` saved before dispatch | Resume by run ID. Without one reconcile the uncertain request. |
| `UNKNOWN` with unresolved phase | Keep the slot and poll read-only evidence. Bind a uniquely attributable result or record proven failure. |
| `FAILED` or `RELEASED` | Release the slot and persist the outcome notice in the same transaction. |

A timeout or crash cannot establish rejection. Use provider operation references and run/deployment links where available. Timestamps or a matching SHA alone cannot distinguish manual runs. If evidence is insufficient, leave the operation blocked for operator reconciliation and report how to inspect CI. Never resend a possibly accepted write. Preserve merge evidence on definite deployment failure so a newly confirmed retry skips merging.

### 5. Track the actual deployment

Reuse the default-branch CI context in `deployments.py`, checking its compatibility before merging. GitHub dispatches `deploy.yml` with `version` set to the full SHA (harn requires a `master` workflow ref). Bitbucket selects custom `deploy` with that commit hash. Save the returned run identity and queue `View deployment` together. Extend provider reads to correlate GitHub deployment status `log_url` or Bitbucket pipeline and deployment identifiers with that run. Require matching repository, `staging`, application SHA, successful run and successful deployment. A workflow ref can differ from the application SHA.

Poll pending evidence across restarts. Treat conflicting terminal evidence as uncertain pending review. Use unique event keys per attempt and outcome, plus one full-release key per task. Compute progress and enqueue notices transactionally so concurrent completions cannot lose the final announcement. Retry delivery through the original topic outbox. Manual deployments remain visible through history only.

### 6. Show the selected revision at each step

The following example assumes both services have compatible staging deployments. PR numbers link to the saved PRs. Each service button opens its own preview.

```text
Task #42 · DONE

✅ harn · PR #15 · a853b10 · Verification passed
✅ davo-tools · PR #7 · 17bdf24 · Verification passed

Release progress: 0/2

[ 🚀 Release harn       ]
[ 🚀 Release davo-tools ]
```

```text
Confirm release

Task: #42
Service: harn
Environment: staging
Pull request: #15
Branch: ai/task-42 → master
Verified commit: a853b10
Current master: 8174b69

The pull request will be merged
and the resulting commit deployed.

[ Confirm release ] [ Cancel ]
```

Send the run link as soon as the dispatch is known. After verification, show the deployed merge SHA and the remaining action.

```text
✅ Task #42 released

Service: harn
Environment: staging
Commit: ebc4387
Pull request: #15

Release progress: 1/2

[ View deployment ]
[ 🚀 Release davo-tools ]
```

For a manually merged PR, replace the merge promise with “This pull request is already merged. Deploy current master at ebc4387, including later changes.” Show the actual selected tip and include the later-changes warning only when the tip differs from the merge commit.

## Risks / Trade-offs

- Missing or incompatible service CI → Block before merge, show setup guidance and keep the service in the denominator. `davo-tools` support remains unconfirmed.
- External operations bypass local serialization → Check provider activity and history at each write boundary and retain provider-side deployment concurrency controls.
- A self-deployment replaces the polling process → Persist intent before writes and resume from the shared SQLite volume. A revision unable to start or track releases needs manual recovery.

## Migration Plan

1. Add backward-compatible tables and nullable delivery fields. Restore active and unresolved rollback reservations before accepting callbacks. Leave task, base and publication rows intact.
2. Verify credentials, protected branches and deployment contracts per service. Exercise task 8 from a sanitized pre-upgrade fixture and a self-deployment restart before rollout.
3. For downgrade, stop taking confirmations, reconcile active writes and preserve the database and run IDs. Restore a compatible harn build through the existing manual workflow if needed. Inspect outstanding runs before resuming operations.
