## MODIFIED Requirements

### Requirement: Publish only the verified task branch

During `PUBLISHING`, for each changed project harn SHALL inspect the registered remote task branch before writing. If absent it SHALL use an ordinary Git push of the verified SHA to `refs/heads/ai/task-<id>` at the registered repository and confirm the resulting tip. Initial publication and its retries MUST never force a push. A matching tip SHALL skip the push. A different tip SHALL stop that project's publication and expose both full SHAs.

#### Scenario: Only one project changed
- **WHEN** one of two verified heads differs from its base and the remote task branch is absent
- **THEN** harn pushes exactly that commit and performs no branch write or PR creation for the unchanged project

#### Scenario: A push response is lost
- **WHEN** harn cannot tell whether a push succeeded
- **THEN** it reads the remote tip before any further push and continues to PR lookup if the expected commit is present

#### Scenario: The remote branch differs
- **WHEN** the remote branch points to any other SHA, even an ancestor of the verified one
- **THEN** harn makes no push or PR creation for that project and reports a conflict with the expected and actual SHAs

### Requirement: Complete publication once

harn SHALL enter `DONE` only after every changed project has a confirmed PR for the verified result. It SHALL atomically queue an original-topic summary with all PR links and every selected project's SHA and verification result. The summary SHALL include initial release progress and one pair of Rebase and Release buttons per published open PR. Completion alone MUST NOT merge or deploy.

#### Scenario: A final notification is delayed
- **WHEN** Telegram delivery fails after the final result is committed
- **THEN** the task remains `DONE` and pending delivery resumes without repeating remote operations

#### Scenario: A task publishes two services
- **WHEN** two of three selected projects have confirmed changes and publication succeeds
- **THEN** the summary shows `DONE`, three verification results, both PR links, `Release progress: 0/2` and separate pairs of buttons for the two published services
- **AND** neither selecting a button nor replaying the summary authorizes a remote write

## ADDED Requirements

### Requirement: Guard the post-publication rewrite

Only for a confirmed rebase of a published `DONE` project with a passing check on the candidate, harn SHALL permit a single-ref Git push to the registered repository with `--force-with-lease=refs/heads/ai/task-<id>:<expected-full-sha>`. The lease MUST name the previous verified tip of that exact branch. harn MUST NOT use unconditional force, an implicit lease, a different ref or a fallback push.

#### Scenario: Update the existing PR
- **WHEN** harn rechecks the authorized PR, both tips and the independently verified candidate immediately before the write
- **THEN** it sends only the tested SHA to the exact task ref through the isolated publication transport
- **AND** it confirms the remote tip and the original PR head before recording success, preserving the PR number, URL, target and specification link

#### Scenario: A concurrent change wins
- **WHEN** the branch moves or disappears between the final inspection and the push
- **THEN** the lease prevents replacement or recreation and harn reports the mismatch without changing the expected SHA or attempting a merge

#### Scenario: The host rejects rewriting
- **WHEN** permissions or branch protection deny the leased update
- **THEN** harn reports the refusal safely and cannot switch credentials, weaken protections or open a replacement PR

### Requirement: Reconcile a possibly accepted rewrite

harn SHALL save push intent with the original and candidate SHAs before submission. On interruption or ambiguous outcome it SHALL reconcile by reading the exact remote ref and recorded PR. It MUST NOT repeat the push or allow a competing operation while the outcome remains uncertain.

#### Scenario: Lost response after success
- **WHEN** harn restarts after push intent and the branch and PR both confirm the tested candidate
- **THEN** recovery records the update once and applies the saved continuation rules without a second push

#### Scenario: No conclusive outcome
- **WHEN** the remote cannot be read, the evidence disagrees or the old tip alone cannot rule out an in-flight update
- **THEN** the service remains reserved with reconciliation guidance and no further write
- **AND** a proven rejection permits a fresh confirmed attempt only after revalidation
