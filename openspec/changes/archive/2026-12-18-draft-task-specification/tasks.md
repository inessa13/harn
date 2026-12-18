# Tasks

## 1. Run a task-scoped drafting worker

- [x] 1.1 Build the Ubuntu worker image with the pinned CLI tools and add the Docker SDK and internal model proxy configuration. Document Compose setup, host bind paths and required secrets. Verify from a built worker that both registered checkouts are read-only, its session and shared change are writable, and the model is reachable through the proxy without exposing the upstream key or orchestrator credentials.
  The built-image contract test passed with the local upstream. The staging probe from `harn-drafting:local` through `model-proxy` returned HTTP 200 and `completed` with `gpt-6.2-sol` and response ID `resp_041b7cc2797ce893016b258af78a6087d2a22fa4de34865006`. See the [test server guide](../../../../docs/staging.md#verify-a-live-response-through-the-proxy).
- [x] 1.2 Add SQLite migrations for drafting sessions, run reservations, inputs, deadlines and terminal results. Add the single-agent scheduler and Docker runtime adapter. Reopen an upgraded database containing two prepared tasks and verify zero automatic runs, one run after repeated topic `/retry` for one task, and unchanged registrations and bases. Verify automatic enqueue after a new preparation and one reservation across concurrent scheduler calls.
- [x] 1.3 Implement first and resumed Codex invocations, JSON event parsing and schema validation for questions or a completed draft. Test the pinned CLI contract, thread capture, correct resume input, invalid output, nonzero exit and timeout. Reconcile running, exited and missing containers on restart and verify that collecting a result twice has one effect.

## 2. Deliver questions and resume drafting

- [x] 2.1 Extend durable topic delivery with the current prompt and sent message ID. Queue one message for all questions with the transition to `WAITING_CLARIFICATION`. Test restart before delivery, a failed send, and a second prepared task starting while the first awaits an answer.
- [x] 2.2 Route an allowlisted member's reply to the current prompt to the saved thread. Cover replies from another member, stale messages, another topic, unauthorized senders, concurrent answers and replay of the accepted update. Document the reply interaction in the Telegram guide.
- [x] 2.3 Update the workspace handoff, upgrade pending notices, and show queued, running, waiting and failed drafting states in the existing topic commands. Extend `/retry` to rerun a failed drafting operation. Verify that preparation retry still works, a drafting retry preserves the workspace, and an ineligible retry leaves the task untouched. Update the help, menu and recovery guide.

## 3. Validate and review numbered revisions

- [x] 3.1 Capture the shared change, require all artifacts and run strict validation on the captured files. Persist the immutable snapshot, SHA-256, summary and revision number. Test missing or malformed artifacts, links outside the change, failed validation and byte-for-byte reconstruction after restart.
- [x] 3.2 Deliver the initial summary and ZIP review in the original topic with its revision-bound approval control. Test a large snapshot, partial delivery and reopening SQLite after a send failure. Verify that redelivery reads the saved bytes after an edit to the workspace.
- [x] 3.3 Accept feedback on the current displayed revision, invalidate its button and resume the saved session. Verify that a second validated revision reports the edits and that replying to the superseded revision cannot schedule another run. Document how to review the files and request changes.
- [x] 3.4 Replace ZIP review delivery with the revision card and an in-topic paginated reader. Verify long files, relative paths, switching between files and opening a superseded revision. Verify that all pages and approval use the stored snapshot after edits to the workspace.
- [x] 3.5 Require UTF-8 for new snapshots. Show unreadable legacy paths on the card and allow feedback while approval is unavailable. On upgrade, redeliver the current pending review with the same revision and hash, retire the old ZIP approval and preserve recorded approvals. Cover restart after summary delivery and restart during card delivery.

## 4. Hand off the approved revision

- [x] 4.1 Handle the approval callback by checking actor, group, topic, displayed message, state, revision and snapshot hash. Persist the approval and enter `RECORDING_SPEC` atomically. Test rollback, duplicate clicks, a stale or mismatched binding, unauthorized approval and feedback racing with approval. Document the resulting state and what the displayed approval covers.
- [x] 4.2 Exercise the full path in a test topic with GitHub and Bitbucket checkouts. Start from an existing prepared task, answer a question, request an edit to v1, approve v2 and compare the bytes used by the Telegram reader and the card hash with the saved approval. Restart during a run and during delivery. Verify the task ID, session, both clean bases and single approval, then run the full test suite and strict OpenSpec validation.
  Update the Docker integration test and the [test forum procedure](../../../../docs/telegram.md#verify-approval-in-a-test-forum) to exercise card review and recovery. On a phone, read a long v1, switch files, request an edit and approve v2.
  Staging task #3 reached `RECORDING_SPEC` with one approval and one Codex session. The clarification continuation kept the same running container across restart. The delivery process persisted summary message 201 and exited, and the restarted service delivered card 202. The phone review covered the 4,811-character file, file switching, retired v1 approval and both versions of the edited label. The rendered file bytes matched the saved archives, and the displayed v2 SHA-256 matched the archive and approval. Both clean checkouts kept their original SHAs (`davo-tools` at `158c653e852d43d98da9fdc8825eec5e77be6f91` and `personal_site` at `3f11b0617023f0be086c416235c57d4cf8667372`). After approval, all 202 tests passed with Docker enabled and strict OpenSpec validation passed.

## 5. Select the forum model

- [x] 5.1 Validate `HARN_DRAFT_MODELS` and persist the General selection. Update the Telegram menu, help and configuration guide. Test display from a task topic, restart, repeated callback updates, removal from the configured list and attempts to change the model from a task topic or unauthorized account.
- [x] 5.2 Persist the effective model at reservation and use it for a new or resumed Codex run and for retries. Change the selection during a running operation and verify that it retains its model while the next reservation uses the new selection.
