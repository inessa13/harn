# Tasks

## 1. Persist release state and serialize service operations

- [ ] 1.1 Add idempotent SQLite migrations for previews, attempts, shared service reservations, release events and optional publication markup. Test repeated upgrade of a database with old publications and pending, active and uncertain rollbacks.
- [ ] 1.2 Derive eligibility and progress from confirmed publications and passing verification. Test old `DONE` tasks, no changes, partial publication and independent service failures without modifying development state.
- [ ] 1.3 Implement transactional preview consumption, attempt generation and shared claims with `rollback_runs`. Race releases and rollbacks across aliases, tasks and restarts and verify one winner per repository and environment.

## 2. Verify and merge provider pull requests

- [ ] 2.1 Extend provider contracts to read a PR by number and verify repository, source, verified head, target, merge result and commit ancestry. Test both providers with forks, deleted branches, retargeting, conflicts and missing evidence.
- [ ] 2.2 Add the isolated GitHub merge PUT with expected head and explicit merge method. Extend HTTP and credential tests to prove no fallback, redirects, cross-token use, secret leakage or retry on uncertain writes.
- [ ] 2.3 Implement Bitbucket merge commits and pending-result reconciliation using existing PR permissions. Cover accepted, denied, asynchronous, conflicting and lost responses plus mismatched parents on both providers.
- [ ] 2.4 Update `docs/staging.md` and `docs/releases.md` for direct task PRs, required checks and the Git-token exception. Verify the documented permission split against adapter tests.

## 3. Select candidates and track staging evidence

- [ ] 3.1 Add read-only deployment preflight and divergence checks. Test missing workflows, absent custom pipelines, empty history, denied access, competing runs and staging changes before confirmation with zero writes.
- [ ] 3.2 Implement merge-and-deploy, proven manual merge and deployment retry selection. Test exact merge SHA dispatch, current master after a manual merge and reuse of the failed deployment SHA without remerging.
- [ ] 3.3 Extend `deployments.py` to correlate Actions runs and Pipelines with staging deployments. Verify full SHA payloads and reject unrelated successes, mismatched environments and stale runs even when CI succeeds.
- [ ] 3.4 Persist intent before each write and resume polling on startup. Inject crashes around merge, dispatch and run persistence. Verify unresolved outcomes stay blocked, confirmed results resume once and definite failures allow a fresh attempt.
- [ ] 3.5 Document service onboarding and recovery in `docs/releases.md`. Check that the guide covers incompatible CI, unconfirmed `davo-tools` support, uncertain outcomes, self-deployment and downgrade precautions.

## 4. Deliver task release controls and outcomes

- [ ] 4.1 Add publication keyboards, aggregate `/status` and per-service `/details` using saved data. Test mixed projects, catalog outages, delivery replay and pre-upgrade task 8 without an original keyboard.
- [ ] 4.2 Wire allowlisted preview, confirm and cancel callbacks to the release service. Test context and revision binding, divergence warnings, removed users, stale and repeated callbacks, and cancellation with no writes.
- [ ] 4.3 Queue run links, safe failure guidance, per-service results and a single full-release announcement. Test concurrent successes and delivery interruption in the original topic and verify manual runs remain silent.
- [ ] 4.4 Update `docs/mvp.md`, `docs/telegram.md` and `/help`. Check the examples against actual messages for normal release, deployment only and retry while the task stays `DONE`.

## 5. Scope deployment history

- [ ] 5.1 Resolve registration scope before project reads in `releases.py` and callback routing. Test General, unregistered topics, unchanged members, alias reassignment, explicit project pages and stale navigation or selection buttons with no outside API calls.
- [ ] 5.2 Preserve manual history, ten-entry pages, current-version marking and rollback. Run release and rollback regression tests and check the updated command reference describes both scoped browsing and standalone rollback.

## 6. Verify the complete workflow

- [ ] 6.1 Replay publication through release with both provider adapters and a sanitized task 8 fixture. Verify a confirmed open PR causes one merge and one dispatch and the retargeted manual merge causes only one dispatch.
- [ ] 6.2 Simulate harn replacing itself during deployment with persistent SQLite and another service failing. Confirm resumed tracking, one terminal notice, independent progress and full completion after a deployment-only retry.
- [ ] 6.3 Run the full `uv run --locked --group dev pytest -q` suite including GitHub, Bitbucket, publication and rollback regressions, then `openspec validate --all --strict` from harn. Verify both commands succeed.
