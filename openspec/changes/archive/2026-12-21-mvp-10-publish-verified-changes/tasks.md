# Tasks

## 1. Connect the publication workflow

- [x] 1.1 Confirm MVP 8 and MVP 9 contracts by feeding a verified two-project implementation and provider test doubles into a core workflow test. Reject missing, mixed, stale and unsuccessful results before any remote write.
- [x] 1.2 Isolate `RuntimeRunner`, `ChatNotifier`, `TaskTracker` and `GitProvider` behind plain core interfaces. Add dependency checks for SDK imports and replay identical restart and delivery events with fake adapters for both providers.
- [x] 1.3 Add idempotent SQLite batch and publication journal migrations. Test upgrading a database containing waiting `VERIFYING`, verified `PUBLISHING` and completed `DONE` tasks twice and confirm only eligible handoffs are claimed once.
- [x] 1.4 Wire startup, claim and recovery through the orchestrator. Document the pre-upgrade inventory and rollback in `docs/staging.md` and verify the inspection queries against the migration fixture.

## 2. Preflight and publish verified commits

- [x] 2.1 Extend offline checkout inspection to validate the full set against verified inputs before any push. Test wrong origin, rewritten push URL, branch, dirty files, divergent history and a moved HEAD in the last project, including an unchanged project.
- [x] 2.2 Export the exact objects without credentials and push from a trusted bare repository. With local Git remotes, verify a single explicit SHA refspec, no force options, no worker hooks or credential access and no push for an unchanged alias.
- [x] 2.3 Persist push intent and reconcile absent, matching, conflicting and unreadable remote refs. Simulate a lost response and restart and confirm matching tips skip writes and conflicts retain both full SHAs.
- [x] 2.4 Document Git write access, branch ownership and recovery in `docs/workspace.md`. Exercise the documented remote tip checks against disposable branches.

## 3. Reconcile PRs and report completion

- [x] 3.1 Look up each PR using its registered repository and saved branches. Test changed defaults, one or two changed projects, a reused open PR, mismatched head or link, terminal matches and the final v2 permalink on both providers.
- [x] 3.2 Save create intent, PR number, URL and provider per project. Inject an accepted POST with a lost response, delayed visibility and a crash before persistence. Assert one PR per project and no write on inconclusive lookup.
- [x] 3.3 Persist partial failures and immediately dispatch available links, safe diagnostics and conflict SHAs. Test a second-project error and restart after the first PR, preserving the first result and retrying only unfinished publication.
- [x] 3.4 Extend `/help`, `/status`, `/details` and `/retry`. Test authorization, duplicate updates, simultaneous retries and ineligible states. Assert Codex and verification run counts remain unchanged on publication retry.
- [x] 3.5 Commit `DONE` and its summary together. Test delivery failure across restart and verify all project checks and only changed-project PRs are shown without another push or POST.
- [x] 3.6 Update the README overview, `docs/telegram.md` and `docs/staging.md` for completed publication. Check examples against recorded replies and include the following mixed-provider acceptance procedure.

## 4. Verify the full lifecycle

- [x] 4.1 Run `uv run --locked pytest -v` with Docker and `openspec validate --all --strict`. Confirm the end-to-end automated flow covers recovery, adapter boundaries, one changed project producing one PR and no changes producing none.

### Live checks skipped on 2026-12-21

The project owner accepted the automated test results for MVP-10 and waived checks 4.2–4.6. These items remain unchecked. The automated suite used local Git remotes and simulated provider responses. The live Telegram, GitHub and Bitbucket Cloud publication workflow was not exercised.

- [ ] 4.2 In a new staging Telegram topic submit a two-alias task for an hourly report with GitHub targeting `develop` and Bitbucket using its default. Answer a clarification, approve v1 and verify the recorded snapshot. Use a source with only daily totals and confirm implementation pauses in the same topic.
- [ ] 4.3 Reply “A daily report works” to the current question. Verify the same thread resumes drafting, stale or unauthorized approval cannot start work and implementation waits for “Approve v2” and a distinct confirmed v2 commit. Compare both approved archives with their remote trees.
- [ ] 4.4 Cause the second check to detect a code defect. Confirm neither task branch exists remotely. Retry in the topic and verify the agent fixes the code using the log under v2, with no further approval, and both final commits pass.
- [ ] 4.5 Interrupt publication after the first PR opens. Verify the available link and error on a recoverable failure, restart and send `/retry` for the failed stage. Confirm one GitHub PR and one Bitbucket PR, the original targets, exact verified tips and the same v2 link in both descriptions. Compare the `DONE` summary and both journal entries.
- [ ] 4.6 In separate disposable runs lose a create response and introduce a conflicting remote tip. Confirm recovery finds the existing PR once and a conflict leaves the remote untouched while reporting both SHAs and all available links.
