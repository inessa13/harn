# Spec Delta

## MODIFIED Requirements

### Requirement: Complete publication once

harn SHALL enter `DONE` only after every changed project has a confirmed PR for the verified result. It SHALL atomically queue an original-topic summary with all PR links and every selected project's SHA and verification result. The summary SHALL include initial release progress and one release button per published change. Completion alone MUST NOT merge or deploy.

#### Scenario: A final notification is delayed
- **WHEN** Telegram delivery fails after the final result is committed
- **THEN** the task remains `DONE` and pending delivery resumes without repeating remote operations

#### Scenario: A task publishes two services
- **WHEN** two of three selected projects have confirmed changes and publication succeeds
- **THEN** the summary shows `DONE`, three verification results, both PR links, `Release progress: 0/2` and separate buttons for the two published services
- **AND** neither selecting a button nor replaying the summary authorizes a remote write
