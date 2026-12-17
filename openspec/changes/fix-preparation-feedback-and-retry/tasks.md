# Tasks

## 1. Hide the previous failure in `/details`

**Reproduce.** Fail preparation, accept `/retry`, then request `/details` before the worker runs. The reply shows `PREPARING` together with the old failure.

- [ ] 1.1 Render the failure section only in `FAILED` and update the `/details` entry in the Telegram guide. Test the original failure, the interval immediately after retry, a restart, a successful handoff and a second failure with a different reason. Include a pre-upgrade task with a saved failure.

## 2. Refresh the meta-repository on `/retry`

**Reproduce.** Prepare both checkouts, then cause a failure creating the shared scaffold. Fix the scaffold, publish corrected verification settings, and issue `/retry` without `/repos`. The worker can reuse both checkouts and skip the catalog read entirely.

- [ ] 2.1 Refresh the catalog in the retry worker, revalidate every selected alias and apply its verification settings. Document the retry behavior in the workspace guide. With a local Git meta-repository, verify that all projects use one corrected revision while their saved branches and SHAs survive a changed target or advancing remote. Cover an invalid entry for an existing checkout and a restart after retry acceptance.

## 3. Explain the wait in `SPEC_DRAFTING`

**Reproduce.** Complete preparation and inspect the service log and original topic. The task has entered `SPEC_DRAFTING`, but neither destination reports that the workspace is ready or explains why drafting has not started.

- [ ] 3.1 Log the committed handoff, queue its topic notice atomically, and show the same explanation in `/details` for existing tasks. Document the handoff in the Telegram guide. Test recovery of a pending notice after restart and one queued notice when completion is replayed. Run the cross-task acceptance scenario below.

**Cross-task acceptance.** Register two projects with a required setting missing from the second. Observe the failure in `/details`. Correct the setting on the selected meta-repository branch, change a verification setting on the first project, and send only `/retry`. Check that the old error immediately disappears, the first checkout retains its base, both corrections take effect and the same task reaches `SPEC_DRAFTING`. Confirm the log names the task and both states, the original topic receives one handoff notice, and `/details` explains why drafting is waiting.

## 4. Explain remote reference lookup failures

**Reproduce.** Read the Bitbucket meta-repository successfully over SSH. Select a different Bitbucket project by its HTTPS catalog URL and make its remote ref lookup fail. The reported error, `Could not read the remote references. Check repository access.`, hides the selected transport, target and Git diagnostic.

- [ ] 4.1 Report the project, operation, selected transport, credential-free destination, requested ref and supported cause. Document a Bitbucket example in the workspace guide. Exercise SSH public-key rejection, host key verification failure, ambiguous project path or permissions, HTTPS authentication failure, a missing branch and unrecognized stderr. Verify the same safe diagnostic in the service log, original topic and `/details`. Inject a marker representing a credential into stderr and verify its absence from logs, SQLite and Telegram. Check that the unknown-error case includes the exit code.
