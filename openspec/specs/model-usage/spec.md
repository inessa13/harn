# model-usage Specification

## Purpose

Account for Responses API token usage and show cumulative usage and an estimated USD cost in Telegram.

## Requirements

### Requirement: Record model response usage once

The model proxy SHALL keep the upstream API key and record Codex usage in a separate SQLite database, including `/ask` turns in the existing Codex session. It SHALL process JSON results and final stream events, including incomplete responses with usage, and deduplicate by provider response ID. It SHALL retain the task ID when available and the provider's actual model and service tier.

#### Scenario: A question resumes the draft conversation

- **WHEN** a member enables `/ask` during draft review and sends a question in the task topic
- **THEN** the proxy counts each response from the resumed Codex session toward the same task and the service

#### Scenario: A response is observed more than once

- **WHEN** the same provider response ID appears again during accounting
- **THEN** the response contributes at most once to task and service totals, including after a proxy restart

#### Scenario: Generation ends incomplete

- **WHEN** a final streaming event or a non-streaming response indicates incomplete generation and contains usage
- **THEN** its reported token counts are recorded for the original task and service

### Requirement: Report usage for a task or the service

harn SHALL expose `/usage` to allowlisted members in the forum menu and help. In a registered task topic it SHALL report cumulative usage for that task. In General it SHALL report all service usage since accounting was enabled.

#### Scenario: Two tasks use the proxy

- **WHEN** members request `/usage` in General and in one of two task topics
- **THEN** General includes both tasks and the topic report includes only usage attributed to that task

### Requirement: Report token counts and estimated cost

The report SHALL show input, cached input and output tokens and an estimated cost in USD using the actual model and service tier. Cached input is part of total input and SHALL use its applicable rate. Changing the selected model SHALL preserve previously calculated costs. The report SHALL identify exclusions from the estimate and gaps in token counts or task attribution.

#### Scenario: Multiple models, tiers and cached tokens contribute to totals

- **WHEN** Codex receives responses using different models or service tiers and some input tokens are cached
- **THEN** the task report includes its own entries and General includes all recorded entries
- **AND** the estimated cost applies the corresponding rates once per response, with cached input counted at the cached rate

#### Scenario: A tariff or token count is unavailable

- **WHEN** a response uses an unpriced model or tier, or some of its token counts are unavailable
- **THEN** reported totals include available token counts and estimates
- **AND** the report discloses the affected responses and which amounts are missing
