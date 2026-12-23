# Design

## Context

Codex uses the internal Responses API proxy for task work. Questions sent while `/ask` is enabled resume the draft's Codex session through the same worker queue. Only the proxy sees the provider's final usage for every request.

## Goals / Non-Goals

- Attribute responses to tasks across turns and restarts, including questions in an existing session.
- Report cumulative token counts and estimated USD cost for a task and for the service.
- Keep question handling unchanged. Accounting covers requests observed since the proxy began recording usage.

## Decisions

1. **Attribute requests at the proxy.** Configure the Codex provider with an internal task ID header for every run, including resumed turns. Strip the header before forwarding. Counting at the Telegram or worker level would miss multiple provider calls within a turn.
2. **Persist one record per response.** Use a separate SQLite volume so the proxy needs no access to the orchestrator database. Create a pending record before forwarding, then fill it from the JSON result or terminal stream event, including incomplete results with usage. A unique provider response ID prevents double counting across restarts. The orchestrator reads task or service totals through the proxy's internal `/usage` endpoint.
3. **Save the estimate with the response.** Use the actual model, service tier and applicable input-length band. Charge cached input at its own rate, subtract it from total input before pricing uncached tokens and add the output cost. Saving the estimate keeps past costs stable when the selected model or tariffs change. See [OpenAI streaming events](https://developers.openai.com/api/reference/resources/responses/streaming-events/) and [API pricing](https://developers.openai.com/api/docs/pricing).

## Risks / Trade-offs

- If a stream ends early or rates are unknown, retain available counts and disclose gaps and exclusions in the report.
- Workers running during an upgrade may omit the task ID. Include unattributed requests only in service totals and report their count.
- Restoring inconsistent databases can misattribute usage. Preserve the usage volume alongside the orchestrator database and its original task IDs.
