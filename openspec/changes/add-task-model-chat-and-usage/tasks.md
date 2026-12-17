# Tasks

## 1. Answer task questions

- [ ] 1.1 Add `/ask <text>` with the existing forum access rules. Persist and deduplicate accepted questions. Save revision context at enqueue and fix the forum model at reservation. Cover questions before and after the first revision, follow-ups with up to five prior pairs, topic isolation and the 64 KiB text cap with a truncation notice.
- [ ] 1.2 Send the request through the internal proxy. Save the answer before dispatching ordinary Telegram messages, resume pending delivery after restart and report interrupted requests with uncertain outcomes. Verify redelivery of the Telegram update, restart around provider dispatch and restart during multipart Telegram delivery.

## 2. Record and report usage

- [ ] 2.1 Attribute Codex and `/ask` requests to their task where available. Persist terminal response metrics in the proxy's separate SQLite database and deduplicate by provider response ID. Test with a local upstream serving streaming and JSON responses, including an incomplete response with usage and a response with missing metrics.
- [ ] 2.2 Add `/usage` with task and General scopes. Estimate USD cost using actual model and service-tier rates and report coverage gaps. Verify model and tier changes, cached token billing, unknown rates, missing token counts and persistence after restart.
- [ ] 2.3 Update Telegram and deployment guides. Verify one live Responses API request through the deployed proxy with the project key. Run the full test suite and `openspec validate --all --strict`.
