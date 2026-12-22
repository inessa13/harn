# Design

## Context

The staging investigation on 2026-12-22 reproduced the preview failure on harn `8893e46` with read-only provider calls. The task #11 publication and GitHub PR #8 both identified `ai/task-11` at `cba1b3c`. Git returned the same source. The PR was open, conflicted and not a draft. Its base was `dc3bd3e`, the first parent of live master `97ef66c`. Both the branch API and Git returned that newer revision. The task had one unique commit and lacked six master commits.

`HostedRepository.inspect_pull` reduces the destination comparison to `current_base`. In `task_releases.proposal` a false value shares a guard with draft status before the ancestry check. Both buttons reach that guard. The reproduced response was “PR is not ready. Check draft status and master revision.” No task #11 preview or rebase attempt was stored. The historical callback response itself was never recorded. The simulated provider in `tests/test_rebases.py` inherits a true default for this field, so the conflict fixture missed the failure.

`releases.callback` returns most early failures as strings. `telegram.handle_update` passes the result to `answer_callback_query` and loses the source message ID when building the incoming request. Successful previews use a queued reply. There is no matching durable error path before preview creation. Project history pages currently offer rollback targets and pagination only.

## Goals / Non-Goals

Use the same evidence rules on initial selection, confirmation, restart and pre-push revalidation. Keep the existing checks for fresh merge readiness, exact leases, clean tests, conflict consent, service ownership and manual deployment. Limit keyboard changes to the originating message. This plan introduces no changes to live task data, new Git credentials or chat-wide cleanup.

## Decisions

### Separate live tips from the reported destination

Expose the full destination SHA alongside the existing master tip and readiness evidence in both adapters. Compare full revisions internally. Abbreviate only for display when unambiguous. Reuse the provider ancestry query on a mismatch. Waiting for the PR snapshot to refresh before any replay can indefinitely block the operation needed to update a conflicted PR. Trusting all mismatches would hide an unrelated destination or inconsistent remote.

| Evidence for an open, eligible PR | Rebase | Release |
| --- | --- | --- |
| Verified head lacks master, destination matches or is a proven ancestor | Preview against live master | Preview required update subject to staging checks |
| Verified head contains master, destination lags | Preview no-op | Explain the lag and block merge |
| Verified head contains master, destination matches | Preview no-op | Require fresh readiness and existing release gates |
| Broken identity, draft, divergent or unknown evidence | Explain and stop | Explain and stop |

Verify the exact source, target, repositories, PR identity, confirmed publication, matching live master readings and verified source readings before accepting lag. Invalid or missing SHAs fail closed. Preserve the separate merged-PR path with a possibly deleted source. Keep the observed PR destination as diagnostic information outside the equality comparison of authorization snapshots. Only a validated refresh toward the same master can be ignored. The verified master, source, staging and action remain bound. Recheck before push and retain the current lease and reconciliation protocol.

After a clean update use the existing readiness wait when the new source is proven and only the PR destination or merge checks are pending. Recheck the full authorization before handoff and again at merge submission. A timeout reports the remaining check. A replay conflict always ends automatic continuation. A subsequent change in actual master invalidates consent even if the PR still shows the previous value.

### Retire a message row before making remote reads

Pass the Telegram chat, topic, message ID and inline markup from the callback to the task action handler. Check account, bot message, topic, saved task selection and callback membership locally. Resolve ownership of confirmation tokens before touching those controls. Keep existing action formats for previously sent task keyboards. Do not rely on a callback string alone to identify a message.

Use an additive SQLite record keyed by chat, topic, message and control group. Group both project actions by selection and the confirmation pair by preview. Claim the group atomically with the update ID, intended keyboard change and a pending response. Acknowledge promptly and attempt the markup edit before catalog, Git or provider reads. Filter the original markup using all retired groups for this message. Serialize edits per message and recompute on retry to prevent an older edit restoring a removed row. Remove the entire markup only if no controls remain. Other messages continue to pass the normal eligibility and service checks.

Retiring a button conveys no authority. Keep preview creation and durable delivery together. For confirmation, link the pending response to the existing preview token and atomically record consumption, service claim and attempt or refusal. Recheck the requester, topic, generation and snapshot. Use separate delivery state for edits and replies. A duplicate callback acknowledges the prior selection without issuing new work. An interrupted selection with no committed effect can expire with a topic message requesting fresh `/details`. For an interrupted confirmation inspect the durable token and operation journals before reporting its outcome. Resume an existing attempt through its original coordinator only.

### Explain one failed check at a time

Carry a safe reason code, operation, stage and validated evidence through the handler. Split the current combined draft, destination and prior deployment guards. Compare individual snapshot fields for stale confirmations. Format an English message using trusted task and service data and a short next step. Record the safe reason and stage with the update or existing operation, retaining enough to trace a failed preview without creating a release attempt. Route early reports through the SQLite reply queue. Enrich the existing terminal event for later failures to avoid duplicate messages.

The following example shows a hypothetical mismatch between live sources. In the observed case only the PR snapshot lagged.

```text
Task #11 · harn · PR #8
Rebase blocked during branch checks
Git reports master at 97ef66c. The branch API reports dc3bd3e.
No branch update, merge or deployment started.
Wait for the two master revisions to match, then use /details.
```

Use explicit templates for draft state, wrong target, moved branch, busy service, missing approval, access denial, provider outage, failed verification and changed staging. For unexpected errors give a safe stage, reference and operator guidance. Report a provider status when available. Exclude raw exceptions, payloads, command output, private URLs, secrets and callback tokens. Acknowledge any completed step and distinguish an uncertain write from a proven refusal. Never invite a retry of an ambiguous push, merge or dispatch. Unauthorized and unbound callbacks get a generic acknowledgement only.

### Close a history page independently of rollback

Append a final Cancel row to each nonempty project page in `releases.page`, independent of rollback availability and pagination. Keep the overview and `/rollback` prompt unchanged. Give each new page a distinct opaque identifier with a compact history-only dismissal callback. Bind the delivered bot message to chat, topic, page and message ID. Check the binding on page controls before any catalog or provider call. Preserve existing scope checks on navigation and rollback selection. A valid dismissal uses the existing allowlist, including in General, and affects only the clicked page. It never calls rollback confirmation handling.

Mark the page closed before requesting deletion of that exact bot message. A missing message already satisfies dismissal. On permanent deletion refusal replace the body with “Release list closed.” and remove the keyboard. If both operations fail, keep callbacks inactive and queue a single safe explanation. Retry transient delivery failures across restart. A fresh history command produces a new page. Navigating does not remove prior messages automatically. The new button appears on newly rendered pages.

## Risks / Trade-offs

- A separate tap can have a different Telegram update ID. The message and group key covers that race, while service reservations cover confirmations from different messages.
- Editing a shared message affects all readers. Keep other project rows and let members obtain fresh eligible actions through `/details`.
- Telegram delivery can be uncertain after a crash. Deduplicate logical events, tolerate an unchanged keyboard or already deleted page and never replay business operations to restore feedback.
- Provider refresh can lag indefinitely. Limit automatic waiting to the existing clean release window and keep merge blocked until its evidence is current.

## Migration Plan

Add callback, message binding and pending delivery records through the idempotent startup migration. Preserve existing preview tokens, operation journals and historical task action buttons. Back up SQLite and verify upgrade and reopen on a published-task fixture. On downgrade, drain pending edits and reports, reconcile active writes, and retain the additive data. Older builds cannot enforce message retirement or close newly rendered pages. Use isolated fixtures for acceptance and leave the real task branch untouched.
