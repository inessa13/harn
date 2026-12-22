# Tasks

## 1. Persist rebase history and reserve the service

- [x] 1.1 Add SQLite migrations for attempts, turns, checks and delivery through `Store.open`. Open a pre-upgrade database twice and assert unchanged publications, release counts and rollback claims.
- [x] 1.2 Derive the effective verified head per project after validating the original batch in `release_runs`. Test absent history, two successful updates, a failed attempt and a broken chain against the original evidence.
- [x] 1.3 Extend preview consumption and service reservations to cover both modes. Race confirmations across aliases, tasks and rollbacks and prove that one wins while a different service proceeds.
- [x] 1.4 Document upgrade, legacy confirmations and downgrade in `docs/releases.md`. Check the procedure against a migrated fixture with an active release and a previously published task.

## 2. Inspect the PR and replay the branch

- [x] 2.1 Separate source identity, live master ancestry and merge readiness in provider inspection and release preflight. Extend both provider test suites with current, behind-but-mergeable, conflicting, protected, forked, retargeted and inconclusive PRs.
- [x] 2.2 Build a disposable bare Git repository and a fake PR #8 for task #11. Commit different edits to the same lines on `ai/task-11` and `master` and assert a real Git replay stops in conflict without touching a live remote.
- [x] 2.3 Implement persistent isolated checkouts, exact fetches, current-head detection and replay checkpoints. Test a clean multi-commit rebase, a repeated no-op, missing workspace, unrelated histories, empty diff and restart without modifying the original checkout.
- [x] 2.4 Describe attempt storage and cleanup in `docs/workspace.md`. Verify cleanup tests remove only resources owned by finished attempts and leave pending decisions recoverable.

## 3. Resolve conflicts and collect decisions

- [x] 3.1 Bind the approved archive, both versions, base and decisions to a separate Codex session through the existing proxy and shared scheduler. Test digest rejection, model retention, run recovery and credential isolation.
- [x] 3.2 Implement structured resolution and question results, persist conflict history and validate scoped edits before continuing. Use the task #11 fixture with a deterministic worker to assert both changes survive and invalid or out-of-scope edits cannot advance.
- [x] 3.3 Queue questions with alternatives and recommendation and bind Reply to a delivered message and round. Test two projects, two rounds, restart, authorized teammates, competing answers, stale or unauthorized replies and requester cancellation.
- [x] 3.4 Document conflict questions and cancellation in `docs/telegram.md`. Match examples against rendered questions and verify a pending answer occupies no agent slot.

## 4. Verify and publish one candidate

- [x] 4.1 Extend the verification runtime with an isolated candidate source and separate run journal. Run Docker tests proving the saved image and command check only the exact new SHA in a clean container without worker files or secrets.
- [x] 4.2 Recover checks by run ID and implement fresh confirmed retries. Inject nonzero exits, missing settings, container loss, restart and stale results and assert zero remote writes until a valid new pass.
- [x] 4.3 Add a restricted single-ref leased push using trusted pack validation and existing credentials. Test exact arguments, ref deletion or movement, wrong task, host rejection and unchanged ordinary publication on both transports.
- [x] 4.4 Persist push intent and reconcile Git and PR evidence. Simulate a lost response, delayed provider reads, a crash before submission and master moving before or during push. Assert at most one submission and no merge on stale or uncertain evidence.
- [x] 4.5 Update `docs/mvp.md` and `docs/releases.md` with the lease exception and recovery procedure. Walk through confirmed success, definite refusal and unknown outcome using the disposable remote.

## 5. Connect release orchestration and Telegram controls

- [x] 5.1 Add project action pairs, single-use previews and callback routing. Test completion and `/details` on new and historical tasks, wrong requester or topic, cancellation, replay and standalone operation without deployment configuration.
- [x] 5.2 Wire the recoverable rebase coordinator into startup and transfer a clean release atomically to the merge journal. Test restarts around handoff, pending checks, stale staging, authorization changes and exact merge-parent and deployment proof.
- [x] 5.3 Require fresh release consent for every conflicted replay. Exercise task #11 through both buttons and verify standalone mode never merges or dispatches and release mode waits for confirmation of the new head even after restart.
- [x] 5.4 Deliver results and expose stage, effective SHA, decisions, failure, retry or reconciliation in `/details`. Test delayed delivery and update replay with independent project progress and unchanged `DONE` and `/retry` behavior.
- [x] 5.5 Update `/help`, `docs/telegram.md` and `docs/releases.md` for the two actions and their confirmation boundaries. Check examples against the tested keyboards, release notices and task #11 walkthrough.

## 6. Verify the integrated workflow

- [x] 6.1 Exercise both providers across current, clean, automatic conflict resolution, multi-round clarification and failed tests using isolated repositories and fake provider, Telegram and CI endpoints. Assert the original PR identity and exact counts of pushes, merges and dispatches.
- [x] 6.2 Run `uv run --locked pytest -v` including Docker integration coverage. Confirm the manual merge with deleted source, deployment retry, rollback, initial publication and multi-project recovery regressions pass.
- [x] 6.3 Run `openspec validate --all --strict` from the harn root and verify every change and capability passes.
