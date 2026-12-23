# Tasks

## 1. Record and report usage

- [x] 1.1 Attribute Codex requests, including resumed `/ask` turns, to their task where available. Persist terminal response metrics in the proxy's separate SQLite database and deduplicate by provider response ID. Test with a local upstream serving streaming and JSON responses, including an incomplete response with usage and a response with missing metrics.
- [x] 1.2 Add `/usage` with task and General scopes. Estimate USD cost using actual model and service-tier rates and report coverage gaps. Verify model and tier changes, cached token billing, unknown rates, missing token counts and persistence after restart.
- [x] 1.3 Update Telegram and deployment guides. Verify one live Responses API request through the deployed proxy with the project key. Run the full test suite and `openspec validate --all --strict`.
