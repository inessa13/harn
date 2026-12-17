# Spec Delta

## MODIFIED Requirements

### Requirement: Register a task from its description and project aliases

harn SHALL accept one or more aliases after `repos:` on the first line and a nonempty description below. Each alias requires a URL in the meta-repository's `projects.toml` table `[projects]`. The bot reports the new task ID in the original topic. In a registered topic, harn SHALL route authorized replies to the current drafting question or review to that task's session and direct other ordinary text to the task commands.

#### Scenario: Single repository

- **WHEN** an authorized member sends `repos: service-a` followed by a description in a topic with no task, and the catalog contains a URL for `service-a`
- **THEN** harn creates one task in the `NEW` state with project `service-a` and the supplied description
- **AND** the bot reports the task ID in that topic

#### Scenario: GitHub and Bitbucket repositories in one request

- **WHEN** an authorized member submits a nonempty description and two aliases with catalog URLs, one for GitHub and one for Bitbucket, in a topic with no task
- **THEN** harn creates one task in the `NEW` state with both projects and the supplied description
- **AND** the member receives its ID in the same topic

#### Scenario: Incomplete request

- **WHEN** a request in an empty dedicated topic omits the repository list or the description
- **THEN** the bot explains the reason in the topic, and the topic remains available for a corrected request

#### Scenario: Unknown alias

- **WHEN** a request specifies `repos: service-a, service-b`, the catalog provides a URL for `service-a` and has no entry for `service-b`
- **THEN** the bot reports in the topic that `service-b` is unknown, and harn creates no task record
- **AND** the member can submit a corrected request in the same topic

#### Scenario: Known alias without a URL

- **WHEN** a request specifies `repos: service-a, service-b`, the catalog provides a URL for `service-a` and the entry for `service-b` is empty (`{}`)
- **THEN** the bot reports in the topic that `service-b` has no URL, and harn creates no task record
- **AND** a corrected request with just `service-a` and a description creates one task in the `NEW` state in the same topic

#### Scenario: Ordinary text in a registered topic

- **WHEN** an authorized member sends ordinary text such as `status` in a registered topic outside an active question or review reply
- **THEN** harn replies in that topic with `Use /status to see this task or /help for available commands.`
- **AND** the task keeps its original ID, state, description and projects

#### Scenario: Explicit request in a registered topic

- **WHEN** an authorized member sends another valid `repos:` request in a registered topic
- **THEN** harn confirms the existing task ID and preserves the registration
- **WHEN** an explicit `repos:` request there has an empty alias list or description
- **THEN** harn replies with the corresponding intake error

#### Scenario: A member replies to the current review

- **WHEN** an allowlisted member replies to the current revision in its dedicated topic with requested edits
- **THEN** harn handles the reply as feedback on the displayed task revision and preserves the original registration
