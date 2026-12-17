# Proposal

## Why

Members reviewing a draft in Telegram need to ask questions using the task's saved context. The team also needs cumulative model token usage and estimated costs for each task and for the service.

## What Changes

- Add `/ask <text>` in task topics. Use the registered description, the latest saved revision when the question was accepted and recent questions and answers from that topic.
- Persist questions and answers across restarts. Recover pending delivery and report requests with an uncertain outcome.
- Record Codex and `/ask` usage in the model proxy and add `/usage` for task and service totals.

## Capabilities

### New Capabilities

- `task-model-chat` covers scoped task questions, their durable history and answer delivery.
- `model-usage` covers Responses API accounting and Telegram reports.

## Impact

This change builds on `draft-task-specification` for saved revisions, forum-level model selection, model reservation and the internal Responses API proxy. It extends Telegram command discovery, the orchestrator database and proxy persistence. The upstream key stays in the proxy.
