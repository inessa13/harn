## ADDED Requirements

### Requirement: Retire selected project controls on the originating message

On the first valid selection of Rebase or Release for a project, harn SHALL immediately retire both actions for that project on the clicked message and request the keyboard edit before external preflight. It SHALL preserve the message body, other projects and unrelated controls. Consumed confirmation and cancellation controls SHALL also disappear. Removing controls MUST NOT authorize any remote write.

#### Scenario: Select an action while the provider is slow
- **WHEN** an allowed member selects either action for harn on a completion summary, a result or a `/details` message listing two services
- **THEN** the bot promptly acknowledges the click and requests removal of the harn pair before waiting for catalog or provider reads
- **AND** the other service and any deployment link remain available, and a successful preview has its own confirmation and cancellation buttons

#### Scenario: The preview fails or is cancelled
- **WHEN** selection fails preflight or the requester cancels the preview
- **THEN** the used controls remain retired and the topic explains how to get eligible actions from a fresh `/details`
- **AND** the original message text remains visible even if its last keyboard row is removed

#### Scenario: Two clicks race or a message cannot be edited
- **WHEN** members tap opposite buttons on the same project row, an update is replayed or Telegram delays or refuses the edit
- **THEN** at most one selection wins for that message and project, and a visible retired button cannot start a second preview
- **AND** a delayed edit cannot restore other retired controls or suppress the winning preview or error

#### Scenario: Confirmation is consumed
- **WHEN** a requester confirms, cancels or encounters a stale confirmation after a valid preview
- **THEN** the preview loses both controls and replay cannot initiate work or create duplicate outcomes
- **AND** a valid confirmation remains subject to the existing single-use authorization and service reservation

#### Scenario: Someone tries another member's confirmation
- **WHEN** a callback is forged, from an unauthorized account or another topic, or uses someone else's confirmation
- **THEN** the bot leaves valid controls and authorization intact and posts no task information to the caller's topic

### Requirement: Report actionable failures in the task topic

For authorized Rebase and Release interactions, harn SHALL reliably post a readable error in the original topic for failures during selection, confirmation or execution, including refusals before an attempt exists. It SHALL identify the task, project, action, stage, known PR, specific cause, available evidence, effects and safe next step. A transient callback notification alone MUST NOT serve as the error report.

#### Scenario: Live master readings conflict
- **WHEN** the branch API and Git report different master tips for task #11 while preparing Rebase
- **THEN** the message names harn, PR #8, the preview stage, master and each source's revision, states that no branch update started and directs the member to refresh with `/details` once the tips agree
- **AND** the message remains readable after the callback expires and no attempt, push, merge or deployment is created

#### Scenario: A different check fails
- **WHEN** the PR is a draft, the source moved, a service is busy, a catalog read fails, staging changed or provider access is denied
- **THEN** the message distinguishes the actual failed check and gives a corresponding remedy, including expected and observed values or provider operation and status where safe
- **AND** harn excludes credentials, raw provider responses, callback secrets, stack traces, unfiltered logs and unrelated task information

#### Scenario: A later step fails
- **WHEN** verification fails, a push outcome is uncertain or a merge or deployment is blocked after a verified update
- **THEN** the topic distinguishes completed, skipped and uncertain steps and provides the relevant commit, check result or run link when available
- **AND** a definite failure explains how to retry safely while uncertainty directs the member to reconciliation without inviting a duplicate write

#### Scenario: Delivery is interrupted
- **WHEN** a valid click is accepted and the process restarts or Telegram temporarily rejects the error message
- **THEN** delivery resumes in the same topic without repeating a write, losing the explanation or scheduling a second report for a replayed update
- **AND** failure to answer the callback or edit the keyboard cannot prevent delivery

### Requirement: Dismiss a project release history page

Every nonempty `/releases <project> [page]` history page SHALL include a separate `Cancel` button. An allowlisted personal account in the original chat and topic SHALL be able to dismiss that bot message, including the release list, rollback controls and navigation. Dismissal MUST NOT query deployment providers, alter deployment history or create, confirm, cancel or interrupt a rollback.

#### Scenario: Close the harn release list
- **WHEN** a member selects Cancel on `/releases harn` in General or a permitted topic
- **THEN** the bot removes that history message with all its buttons, without deleting the command, other pages or an existing rollback confirmation
- **AND** repeated clicks and delayed navigation or rollback selections from the dismissed message have no effect

#### Scenario: Close a subsequent page
- **WHEN** a member opens a page using Previous, Next or an explicit page number, including a page without eligible rollback targets
- **THEN** that page has its own Cancel button that works even if the catalog or provider is unavailable
- **AND** opening a new history list remains possible and the existing Cancel on a rollback confirmation retains its requester-only meaning

#### Scenario: Deletion is unavailable
- **WHEN** Telegram rejects deletion of an existing history page but allows editing
- **THEN** the bot replaces the list with a short dismissal notice and clears the keyboard
- **AND** if removal and editing are both impossible, it reports the limitation in the original topic and keeps the dismissed controls inactive

#### Scenario: Invalid dismissal
- **WHEN** a caller is unauthorized or the callback does not belong to the original bot history message in that chat and topic
- **THEN** no message is removed or changed and no rollback or deployment operation starts
