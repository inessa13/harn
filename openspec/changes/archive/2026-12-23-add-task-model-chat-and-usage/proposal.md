# Proposal

## Why

The team needs to see how many tokens each task consumes and how much the service spends across tasks. A single Codex turn can make several requests, and the model and service tier can vary between responses.

## What Changes

- Record token counts and estimated USD costs in the model proxy for each Responses API result, including questions in an existing Codex session.
- Add `/usage` to the forum menu and help. Show task totals in a registered topic and service totals in General, with warnings for missing data.

## Capabilities

### New Capabilities

- `model-usage` covers Responses API accounting and Telegram reports.

## Impact

Codex workers send the task ID to the internal proxy. The proxy keeps the upstream key, stores usage in a separate SQLite volume and serves totals to the orchestrator. The existing `/ask` workflow and orchestrator schema stay unchanged.
