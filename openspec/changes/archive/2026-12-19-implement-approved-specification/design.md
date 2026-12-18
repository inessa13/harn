# Design

## Context

The drafting scheduler already serializes reservations, retains Codex threads and reconciles named workers. Recording confirms an immutable SQLite archive in a separate service loop.

## Goals / Non-Goals

Advance recorded tasks through local implementation to VERIFYING. Independent clean checkouts, publication, PRs, model chat and usage accounting remain separate.

## Decisions

- Extend draft_runs in place with a default drafting stage and optional revision binding. Keep the existing slot index and cleanup ordering. Record per-project heads by run. Legacy IMPLEMENTING tasks wait for /retry.
- Restore the verified archive before launch and persist initialization so retries preserve tasks.md. Reuse the task thread, question delivery and draft approval flow. A new revision gets a fresh specification copy and the existing repositories.
- Use a disposable disk volume for implementation scratch files and a configurable Docker memory limit. During staging, memory-backed dependency downloads coincided with out-of-memory kills in the worker, orchestrator and proxy on a 2 GiB host.
- Use a separate outbound network for implementation. Inspect the stopped worker's repositories in a fresh offline worker image with read-only mounts. Keep credentials and control files outside both containers.
- Require mutually exclusive JSON outcomes for changes, existing coverage and requirement changes. Compare the outcome against inspected heads. Commit the terminal result and topic event together.

## Risks / Trade-offs

Dependency access allows outbound traffic from untrusted builds. Deploy only for trusted projects and restrict egress at the deployment boundary where needed. A crash may repeat read-only inspection. A failed Git check leaves local work for repair in the next attempt.
