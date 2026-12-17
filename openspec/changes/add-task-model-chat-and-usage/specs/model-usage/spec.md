# Spec Delta

## Purpose

Account for Responses API token usage and show cumulative usage and an estimated USD cost in Telegram.

## ADDED Requirements

### Requirement: Record model response usage once

The model proxy SHALL keep the upstream API key and persist usage in a separate SQLite database. It SHALL account for Responses API results from Codex and `/ask`, including normal JSON and final stream events. It SHALL account for an incomplete response when it contains usage, and deduplicate entries by provider response ID. Records SHALL retain the task association when available and the actual model and service tier reported by the provider.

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

- **WHEN** Codex and `/ask` receive responses using different models or service tiers and some input tokens are cached
- **THEN** the task report includes its own entries and General includes all recorded entries
- **AND** the estimated cost applies the corresponding rates once per response, with cached input counted at the cached rate

#### Scenario: A tariff or token count is unavailable

- **WHEN** a response uses an unpriced model or tier, or some of its token counts are unavailable
- **THEN** reported totals include available token counts and estimates
- **AND** the report discloses the affected responses and which amounts are missing
