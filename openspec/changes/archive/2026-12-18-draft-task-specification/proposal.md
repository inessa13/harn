# Proposal

## Why

Preparation leaves the team with clean checkouts and an empty shared change. The next step in the MVP is to turn the task description into a specification the team can discuss and approve in its original topic. [Task lifecycle](../../../../docs/mvp.md)

## What Changes

- Start a drafting run for a prepared task, automatically after new preparation or by topic `/retry` for tasks already waiting in `SPEC_DRAFTING` on upgrade. Give Codex read-only access to the registered project checkouts and write access to the shared change and its task session.
- Post clarification questions together, accept an authorized reply and resume the same Codex thread. A task waiting for a member releases the worker.
- Validate a completed draft with OpenSpec and publish its summary and review card. Members can use **Read vN** to browse the saved files in Telegram and **Approve vN** to approve that snapshot. Feedback withdraws approval for the revision and resumes drafting.
- Upgrade pending ZIP reviews to cards with the saved revision number and hash.
- Add `/model` to show the forum-wide model and let allowlisted members change it in General. Reserve every drafting operation with a fixed model.
- Persist approval of the displayed bytes and hand off to `RECORDING_SPEC`. Writing the approved commit to the meta-repository and starting implementation belong to the subsequent stage.

## Capabilities

### New Capabilities

- `specification-drafting` covers task-scoped Codex runs, clarification, revision review, approval and recovery.

### Modified Capabilities

- `task-workspace` updates the successful preparation notice when automatic drafting becomes available.
- `task-intake` routes replies to an active question or revision through the drafting workflow.
- `telegram-task-commands` reports drafting progress, extends retry to failed drafting runs and exposes forum model selection.

## Impact

This change builds on `fix-preparation-feedback-and-retry`. It extends SQLite task and delivery records, Telegram update handling and the Compose deployment with a Docker-backed runtime and an internal model proxy. The operator guide will cover upgrading existing prepared tasks and exercising a clarification and review with both providers.
