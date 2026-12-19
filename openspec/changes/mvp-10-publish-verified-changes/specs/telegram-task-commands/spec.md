# Spec Delta

## ADDED Requirements

### Requirement: Inspect publication and receive partial results

`/status` SHALL show the current state during publication, failure and completion. `/details` SHALL show the recorded revision link, each project's verification result, verified SHA, publication progress, saved target and available PR links from SQLite. On publication failure harn SHALL immediately queue the available links, affected project when known, operation, safe reason and retry guidance for the original topic.

#### Scenario: Publication conflicts after one PR
- **WHEN** the second remote task branch differs from its verified SHA after the first PR opens
- **THEN** the failure notice and details include the first link, second alias and full expected and actual SHAs
- **AND** status shows `FAILED` even while the provider is unreachable

#### Scenario: Mixed task completes
- **WHEN** two projects pass and only one changes
- **THEN** status shows `DONE` and both the summary and details include two verification results and one PR link

### Requirement: Retry interrupted publication in the dedicated topic

`/help` SHALL explain publication retries. An allowlisted member SHALL be able to send `/retry` without arguments in the original topic after a `PUBLISHING` failure. harn SHALL acknowledge one accepted transition to `PUBLISHING`, clear the active failure and retain prior results. A retry MUST NOT start work for an active or completed publication.

#### Scenario: Two members retry after an API failure
- **WHEN** two members retry the same failure and Telegram replays an accepted update after restart
- **THEN** harn queues one continuation of the saved publication and preserves the already available links

#### Scenario: Retry after completion
- **WHEN** an authorized member sends `/retry` for a task in `DONE`
- **THEN** harn explains the current state without repeating any remote operation
