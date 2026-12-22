# Tasks

## 1. Verify the destination and preserve release safeguards

- [x] 1.1 Extend the disposable task #11 fixture and provider responses with a previous master on PR #8, a newer tip confirmed through Git and the branch API, and a matching verified head. Reproduce the premature refusal for both actions before fixing it.
- [x] 1.2 Preserve the reported destination revision in provider inspection and verify lag by ancestry. Test GitHub and Bitbucket Cloud with equal, older, missing, malformed, unrelated and ahead destinations, source mismatch, fork, draft and retargeting.
- [x] 1.3 Use the verified live tips in standalone and release preflight, confirmation, restart and pre-push checks. Assert lag alone permits the correct preview, snapshot refresh preserves consent, real branch changes stop writes, and current heads skip replay.
- [x] 1.4 Keep merge eligibility strict. Test clean continuation through provider refresh and timeout, conflict reconfirmation, uncertain pushes, failed checks, manual merge with deleted source and deployment retry. Assert exact counts of writes.
- [x] 1.5 Document the difference between PR lag and conflicting live readings in `docs/releases.md`. Verify the operator examples against the provider fixtures.

## 2. Retire used Telegram controls

- [x] 2.1 Add idempotent SQLite migrations for message bindings, retired groups and pending delivery. Open a pre-upgrade fixture twice and verify historical publications, previews, attempts and service reservations remain usable.
- [x] 2.2 Validate the source bot message and topic and claim the selected project row before remote calls. Test prompt acknowledgement and keyboard edits with a blocked provider, both action orders, legacy buttons, two projects, links and the last row.
- [x] 2.3 Retire confirmation and cancellation controls as a pair after local ownership checks. Exercise unauthorized, wrong-topic, stale, cancelled and concurrent callbacks and verify single consumption and no unauthorized edit or disclosure.
- [x] 2.4 Recover edits and pending responses across restarts. Simulate stale markup, reordered edits, deletion, rate limiting and permanent edit failure. Assert no restored controls, duplicate preview or repeated write.
- [x] 2.5 Describe message-local retirement and fresh `/details` in `docs/telegram.md`. Check the examples against rendered keyboards.

## 3. Deliver useful failures to the task topic

- [x] 3.1 Split combined eligibility errors and capture safe evidence. Test draft, tip disagreement, changed target, stale consent, unavailable catalog, busy service, denied provider and changed staging as distinct outcomes.
- [x] 3.2 Queue preview and confirmation failures in the original topic and enrich existing attempt events. Verify stage, cause, relevant values, effects and remedy for both buttons, including failed tests, blocked merge and ambiguous push or deployment.
- [x] 3.3 Test acknowledgement expiry, callback replay, send failure and restart around preview and confirmation commits. Assert one logical response, no phantom attempts, safe recovery of committed operations and no credential or raw payload leakage.
- [x] 3.4 Add sample reports and recovery steps to `docs/telegram.md` and `docs/releases.md`. Compare them with tested messages for a definite refusal and an uncertain outcome.

## 4. Dismiss release history pages

- [x] 4.1 Add a distinct Cancel row to project history pages and bind the action to the delivered message. Verify `/releases harn`, explicit page numbers, Previous and Next, General, task topics, pages without rollback candidates and Telegram callback size limits.
- [x] 4.2 Close the selected page locally before deleting it. Test offline dismissal, duplicate clicks, forged callbacks, stale page actions, restart, already deleted messages and edit fallback. Verify other messages survive and dismissal never queries CI or changes a rollback.
- [x] 4.3 Update `docs/telegram.md` with separate history dismissal and rollback cancellation examples. Verify the overview and requester-only `/rollback` flow still behave as documented.

## 5. Verify the combined workflow

- [x] 5.1 Exercise both actions through the Telegram handler with a disposable conflicted repository and delayed provider data. Verify the exact live target, fresh consent after conflict, durable refusal on real disagreement and independent control removal.
- [x] 5.2 Run `uv run --locked pytest -v` including Docker coverage and `openspec validate --all --strict` from the project root. Confirm all checks pass without touching live task branches.
