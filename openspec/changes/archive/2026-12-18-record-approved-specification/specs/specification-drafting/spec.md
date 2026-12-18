## MODIFIED Requirements

### Requirement: Accept approval of the displayed snapshot

harn SHALL accept approval only from an authorized personal account in the original group and topic from the current review card. It SHALL bind the action to the task, revision number and snapshot hash. A single SQLite transaction SHALL record the revision, hash, member ID and UTC approval time, enter `RECORDING_SPEC` and enqueue one recording operation for the approved revision.

#### Scenario: Approval races with feedback or a repeated click

- **WHEN** an approval and feedback arrive concurrently, or an approval update is redelivered
- **THEN** only the first eligible action changes the review state and at most one approval exists
- **AND** a superseded button, wrong hash, wrong topic or unauthorized member cannot approve any revision
