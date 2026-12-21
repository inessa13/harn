# Tasks

## 1. Persist verification inputs and attempts

- [x] 1.1 Add idempotent SQLite migrations for requests, project inputs and run history. Open a previous database twice and assert that approvals, heads, sessions and waiting `VERIFYING` tasks are unchanged.
- [x] 1.2 Extend `DraftQueue.save_result` to schedule verification in the handoff transaction. Extend `tests/test_implementation.py` to prove rollback on failed enqueue, single scheduling on replay and complete input capture for zero, one and two changed projects.
- [x] 1.3 Implement sequential reservation and guarded completion. Test unique run IDs, stale callbacks, missing heads and rejection of results belonging to another implementation.
- [x] 1.4 Add backup, migration and inspection steps to `docs/staging.md`. Verify the queries distinguish legacy waiting tasks from new queued attempts.

## 2. Execute and recover independent checks

- [x] 2.1 Build a clean detached checkout from local objects in an isolated volume. Test unpublished commits, absent SHAs, ignored workspace files and an unchanged base with real Git repositories.
- [x] 2.2 Run the configured image and shell command through the runtime adapter. Add Docker tests for separate writable checkouts, dependencies, saved settings, exit code, log capture and absence of service secrets, proxy access and sibling mounts.
- [x] 2.3 Reconcile reservations, launched containers, deadlines and cleanup by run ID. Inject restarts before start, while running, after exit and after result commit. Assert a single result and removal only after persistence.
- [x] 2.4 Document image prerequisites, the temporary-failure exit convention, resource limits and log handling in `docs/workspace.md`. Execute the example checks and confirm they work without the implementation workspace.

## 3. Apply outcomes and handle Telegram retries

- [x] 3.1 Classify test failures and infrastructure interruptions. Test network failure, lost container, timeout, OOM and invalid result, confirming retry preserves earlier passes and changes only the interrupted run ID.
- [x] 3.2 Resume implementation with the failed project's diagnostic log and saved thread. Test that a repair retains the approval and rechecks all heads, while a changed requirement pauses for a new reviewed and recorded revision.
- [x] 3.3 Commit the task-wide outcome and pending notice atomically. Test that every check is required, changed tasks reach `PUBLISHING`, and only justified all-base success reaches `DONE` with the rationale and results.
- [x] 3.4 Extend `/help`, `/status`, `/details`, `/retry` and reliable delivery. Test legacy adoption, failed-stage routing, authorization, concurrent retries, update replay and notification recovery in the correct topic.
- [x] 3.5 Update `docs/telegram.md` and `docs/staging.md`, replacing the old stop at `VERIFYING`. Check that the documented replies distinguish agent tests, independent checks, both retry routes and unchanged completion.

## 4. Verify the integrated workflow

- [x] 4.1 Run `uv run --locked pytest -v` with Docker integration enabled and `openspec validate --all --strict`. Confirm the verification and restart cases ran.
- [x] 4.2 On staging, confirm #3 and #4 stay idle after upgrade. Send `/retry` in each original topic separately. Compare #3's rationale and both passing bases with its `DONE` notice and #4's two local heads with its verification records. Check that no remote branch was created by verification.
- [ ] 4.3 Run new two-project tasks covering one change, both changes and no changes. Trigger a second-project defect, verify both branches stay local, retry and confirm Codex receives the log and both final SHAs pass under the same approval.
- [x] 4.4 Restart staging during a check and while another exits. Remove a disposable launched container before collection. Verify recovery records each available result once and `/retry` repeats only the lost check.
