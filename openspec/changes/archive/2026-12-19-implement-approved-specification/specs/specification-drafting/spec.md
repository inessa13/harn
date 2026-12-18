## ADDED Requirements

### Requirement: Reopen requirements during implementation

Codex SHALL fix code and tests under the current approval. When an approved requirement must change, harn SHALL accept a structured reason, affected requirement and options, enter WAITING_CLARIFICATION and deliver them to the task topic.

#### Scenario: A daily report replaces an hourly report
- **WHEN** only daily totals exist and an authorized member replies to the current question accepting daily reports
- **THEN** the first valid reply resumes SPEC_DRAFTING in the same session with read-only sources and preserves partial implementation
- **AND** implementation resumes under the same task ID only after validation, review, approval and a separate recorded commit for the new revision
