## MODIFIED Requirements

### Requirement: Verify each rebased candidate independently

After every actual rebase or explicit confirmation of a current external head, harn SHALL run the selected project's saved `verification_command` in its saved `verification_image` on a clean checkout of the full candidate SHA in a fresh Docker container. It MUST isolate the check from other projects, working copies, credentials, model secrets, SQLite and the Docker socket. Only a recorded successful exit for that candidate and attempt SHALL permit its acceptance or push.

#### Scenario: The catalog has changed
- **WHEN** a rebase completes after project check settings changed in the catalog
- **THEN** only that project runs with the original verification inputs and no untracked files from conflict resolution
- **AND** a missing saved setting or unavailable candidate blocks the push without substituting current defaults, a previous pass or Codex's report

#### Scenario: Restart during checks
- **WHEN** harn restarts after reserving or launching a rebase check
- **THEN** it reconciles the unique run ID and persists the attempt, SHA, outcome, available exit code and sanitized diagnostics once before cleanup
- **AND** a late result for a superseded candidate cannot authorize publication

#### Scenario: Manual resolution already includes master
- **WHEN** a user confirms a current external SHA with changes relative to master
- **THEN** harn tests that exact SHA and rechecks the live inputs before accepting it without a push
