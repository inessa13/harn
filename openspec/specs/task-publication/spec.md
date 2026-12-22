# task-publication Specification

## Purpose

Publish exactly the independently verified code commits and let the team recover interrupted publication without duplicating pull requests.

## Requirements

### Requirement: Validate every project before publishing any code

harn SHALL automatically process tasks in `PUBLISHING` using the final recorded approval and passing verification results for exactly the selected projects from one implementation. Before the first push harn SHALL check every project's registered origin, local `ai/task-<id>` branch, clean checkout, ancestry from the saved base and HEAD equality with the verified SHA. Any mismatch SHALL block all pushes and PR creation.

#### Scenario: A waiting task survives upgrade
- **WHEN** the orchestrator starts with a verified changed task already in `PUBLISHING`
- **THEN** it processes the saved handoff without a member command or another verification run

#### Scenario: The last checkout fails preflight
- **WHEN** the second project has a changed origin or push URL, wrong branch, dirty work tree, divergent history or unexpected HEAD
- **THEN** harn reports a publication failure identifying that project before any remote write, even if it was unchanged at verification

#### Scenario: Evidence is stale or incomplete
- **WHEN** a result is missing, unsuccessful or bound to another implementation, revision or SHA
- **THEN** harn blocks publication for the entire task

### Requirement: Publish only the verified task branch

For each changed project harn SHALL inspect the registered remote task branch before writing. If absent it SHALL use an ordinary Git push of the verified SHA to `refs/heads/ai/task-<id>` at the registered repository and confirm the resulting tip. It MUST never force a push. A matching tip SHALL skip the push. A different tip SHALL stop that project's publication and expose both full SHAs.

#### Scenario: Only one project changed
- **WHEN** one of two verified heads differs from its base and the remote task branch is absent
- **THEN** harn pushes exactly that commit and performs no branch write or PR creation for the unchanged project

#### Scenario: A push response is lost
- **WHEN** harn cannot tell whether a push succeeded
- **THEN** it reads the remote tip before any further push and continues to PR lookup if the expected commit is present

#### Scenario: The remote branch differs
- **WHEN** the remote branch points to any other SHA, even an ancestor of the verified one
- **THEN** harn makes no push or PR creation for that project and reports a conflict with the expected and actual SHAs

### Requirement: Reconcile pull requests against saved targets

After confirming the remote tip harn SHALL look up a PR for the registered repository, task branch and saved target branch before creation. It SHALL reuse a matching open PR or create a missing one with the final approved specification commit link. It MUST NOT claim success for a PR with an inconsistent destination, source commit or specification link.

#### Scenario: Approval and provider defaults changed
- **WHEN** implementation completed under v2 and one provider has changed its default branch since preparation
- **THEN** both PRs target their respective saved branches and link to the same confirmed v2 commit

#### Scenario: A provider may have accepted creation
- **WHEN** a request times out after the provider creates the PR or the orchestrator stops before saving its response
- **THEN** recovery checks the remote tip and finds the existing PR before another create attempt
- **AND** an inconclusive lookup blocks creation and leaves publication recoverable

### Requirement: Persist and resume publication per project

harn SHALL keep a separate SQLite publication journal keyed by task and project with provider, verified SHA, source and target, approval reference, operation progress and confirmed PR number and URL. It SHALL reconcile interrupted operations on restart. An unresolved failure SHALL enter `FAILED` at `PUBLISHING` and immediately queue available links and the reason. Retry SHALL resume publication only.

#### Scenario: The second provider fails
- **WHEN** the first PR is saved and the second provider fails
- **THEN** the first result remains durable and the original topic receives its link and the second project's error
- **AND** retry reconciles the unfinished work without repeating implementation, verification or a completed write

#### Scenario: The orchestrator restarts between projects
- **WHEN** the first PR is confirmed and the next operation is pending at restart
- **THEN** harn resumes from the journal and each changed project ends with one PR result

### Requirement: Complete publication once

harn SHALL enter `DONE` only after every changed project has a confirmed PR for the verified result. It SHALL atomically queue an original-topic summary with all PR links and every selected project's SHA and verification result. The summary SHALL include initial release progress and one release button per published change. Completion alone MUST NOT merge or deploy.

#### Scenario: A final notification is delayed
- **WHEN** Telegram delivery fails after the final result is committed
- **THEN** the task remains `DONE` and pending delivery resumes without repeating remote operations

#### Scenario: A task publishes two services
- **WHEN** two of three selected projects have confirmed changes and publication succeeds
- **THEN** the summary shows `DONE`, three verification results, both PR links, `Release progress: 0/2` and separate buttons for the two published services
- **AND** neither selecting a button nor replaying the summary authorizes a remote write

### Requirement: Report Git publication failures safely

When reconciliation confirms that a failed push left the branch absent, harn SHALL distinguish authentication failure, insufficient repository permissions and push rejection where Git supplies evidence. It SHALL use fixed summaries without raw Git output or credentials.

#### Scenario: Access is restored after a denied push
- **WHEN** the remote denies write access and the task branch is absent
- **THEN** the task fails at publication with the affected project and a write permission diagnostic
- **AND** a topic retry after access is restored reuses the verified SHA, reconciles the branch and PR and completes without duplicate writes
