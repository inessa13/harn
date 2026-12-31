# Recover a failed PR check

For `inessa13/harn` and `inessa13/davo-tools`, Harn checks GitHub Actions while waiting for the verified PR to become mergeable. The next poll reports a completed failure or timeout in the original task topic. Pending checks retain the 30-minute wait. Drafts, conflicts, missing access, cancelled workflows and branch protection can require separate action on GitHub.

Open **/details** in the task topic to refresh the diagnosis, including for a release that stopped before this upgrade. Check the project, short commit and failed job. **View CI** opens the selected workflow run and **View PR** opens the saved PR. Expired logs can leave only the run or job name. Any allowed member in this topic can choose one recovery action for the current failure.

- **🔄 Retry CI** requests failed jobs of the selected run once. Use this for infrastructure failures. Harn waits for a higher run attempt on the same SHA and retains the independent verification result.
- **🔧 Fix with Codex** gives Codex a read-only checkout, approved specification, change history, saved verification settings and bounded diagnostic evidence. Codex proposes Python application edits and a new regression test. Harn applies those edits in isolation, runs the saved project checks and can push one direct child of the unchanged task head. It preserves the prepared version, original verification and PR. If a decision is needed, use Telegram **Reply** on the current question. The requester can cancel while waiting.

When Harn accepts **Fix with Codex**, it removes the consumed controls on that message and posts a durable request acknowledgement in the topic. This means the repair was queued, not that Codex has started. A stale or rejected click does not post an acknowledgement. Watch **/status** for the active stage, use **/actions** for status with current controls, and open **/details** for durations, verification results and diagnostics. A competing release, rebase or artifact discard cannot start while recovery owns the service. After another failure, inspect the new evidence before deciding again. After success, review the PR and select **Release** for a fresh confirmation. This step also applies with **/auto** enabled.

## Operator checks

Give the GitHub API token Actions read access to list runs, jobs and logs. Retry CI additionally requires Actions write access. Existing Git publication credentials handle the branch update. Keep signed log URLs and raw logs out of messages. See the GitHub [workflow jobs](https://docs.github.com/en/rest/actions/workflow-jobs) and [failed-job retry](https://docs.github.com/en/rest/actions/workflow-runs#re-run-failed-jobs-from-a-workflow-run) endpoints.

Startup adds the SQLite diagnostics table and reuses the existing post-publication journal, verification queue and service reservations. Retain the volume and workspace during upgrades. After a lost response, compare the run attempt or both Git and PR tips to the saved operation. Harn reconciles by reading GitHub and never automatically repeats the write. If the result remains unknown, restore read access and investigate before any manual intervention. Do not reset the reservation or force-push.

## Acceptance check

On a disposable PR, let a test fail and check that the topic reports the correct run before the wait expires. Try a stale button after a rerun. Verify the original SHA survives Retry CI and an unsuccessful independent check. After a verified fix, compare the new commit's parent to the old SHA and check the same PR number, version and approval. Restart during monitoring and confirm that no duplicate request or merge occurs. Confirm Release separately only after review.
