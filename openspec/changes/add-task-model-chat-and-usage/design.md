# Design

## Context

`draft-task-specification` provides durable task revisions, a forum model resolver, a queue for Telegram delivery and an internal Responses API proxy used by Codex. A task question needs a durable model request with its own context and delivery state.

## Goals / Non-Goals

- Answer member questions in their task topic using saved task context.
- Continue delivery after a restart and give a clear outcome for an interrupted provider request.
- Report cumulative token usage and estimated USD cost for a task and for the service.

## Decisions

1. **Capture context on acceptance.** In the transaction that accepts the Telegram update ID, save the question, task description, latest revision reference and up to five successful question–answer pairs available from that topic. Read files from the immutable SQLite snapshot, in stable relative-path order. Apply the 64 KiB file-text limit at UTF-8 character boundaries and disclose truncation. If a legacy file cannot be read, identify omitted context in the answer.
2. **Reserve and deliver independently of drafting.** Save the effective forum model when reserving the question. Submit a non-streaming request through the internal proxy with the recorded model, task context and question. Save the answer and its pending Telegram messages together. Split long answers into ordered text messages that fit the Telegram limit. Recover unsent questions and pending answer delivery. Record a send phase before submitting to the provider so a restart with an uncertain outcome produces a durable retry notice.
3. **Account at the proxy boundary.** Carry the internal task ID with both Codex and `/ask` requests and associate it with the response when available. Parse terminal events from the SSE stream and the ordinary JSON response for provider response ID, model, service tier and usage. Keep separate persistent SQLite storage for these records. Deduplicate by provider response ID across requests and restarts. Track missing usage when the request reached the upstream boundary but no usable terminal metrics were received. Include unattributed usage in the service totals and expose the attribution gap.
4. **Persist the estimate at accounting time.** Use OpenAI tariffs for the actual model and service tier, including any applicable input-length bands. Apply the input rate to uncached input, the cache rate to cached input and the output rate to output. Store the estimate with the response so a model change leaves previous amounts intact. Retain available counts for records with missing metrics or rates and surface the gaps in `/usage`. [OpenAI Responses streaming events](https://developers.openai.com/api/reference/resources/responses/streaming-events/) [OpenAI API pricing](https://developers.openai.com/api/docs/pricing)

## Risks / Trade-offs

- Telegram can accept a message just before its acknowledgement is lost. Resume from the durable delivery position and keep question execution deduplicated even if a reply is delivered twice.
- An upstream request without a saved answer can still incur charges. The proxy records any observed usage, and harn asks the member to initiate a new request if the answer cannot be recovered.
- A service estimate is scoped to responses seen by this proxy since accounting was enabled. Missing tariffs, incomplete metrics and missing task identifiers affect coverage.
