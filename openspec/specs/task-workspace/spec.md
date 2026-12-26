# task-workspace Specification

## Purpose

Provide a durable workspace where every selected repository starts at a recorded commit and all projects share one task specification.

## Requirements

### Requirement: Pick up registered tasks

harn SHALL pick up tasks in `NEW` from SQLite and prepare one task at a time. It SHALL enter `PREPARING` before starting workspace operations and resume interrupted preparation before taking a new task.

#### Scenario: An existing deployment has a registered task

- **WHEN** harn starts with a task in `NEW` created by the previous version
- **THEN** it begins preparation using the original task ID, topic, description and registered repositories without a new Telegram message

#### Scenario: A second task arrives during preparation

- **WHEN** another task is registered while harn prepares the first
- **THEN** harn accepts the registration and prepares the second task after the first finishes or fails

### Requirement: Record the repository base and verification settings

For each registered alias and URL, harn SHALL read its project entry from the meta-repository's `projects.toml`, require nonblank string values for `verification_image` and `verification_command`, and use the project's GitProvider to identify the repository and resolve the target branch to an existing commit. It SHALL persist the repository URL, branch name and base commit SHA in SQLite. A missing or blank `target_branch` selects the provider's default branch.

#### Scenario: A task spans both supported providers

- **WHEN** a GitHub project specifies `develop` and a Bitbucket Cloud project omits `target_branch`
- **THEN** each saved base identifies the tip of its own selected branch at resolution time, even if the Bitbucket default has a different name
- **AND** the same default-branch rule applies when `target_branch` contains only whitespace

#### Scenario: A project fails preflight

- **WHEN** any selected project has a missing target branch, an absent or blank verification image, or an absent or blank verification command
- **THEN** preparation fails for the task and identifies the project and the missing branch or setting

#### Scenario: A retry follows a default branch change
- **WHEN** a prepared project is retried after its provider changes the default branch
- **THEN** harn validates the registered repository identity and reuses its recorded branch and base SHA without resolving a new default

### Requirement: Hand off one persistent workspace

harn SHALL prepare `<HARN_WORKSPACE_ROOT>/<task_id>/` with a `.codex/` directory, a Git working copy under `repos/<alias>/` for each registered project, and one shared OpenSpec change at `openspec/changes/task-<id>/`. It SHALL advance to `SPEC_DRAFTING` only when the change is ready for drafting and every checkout is clean on the local branch `ai/task-<id>` at its saved SHA.

#### Scenario: Two repositories are ready for drafting

- **WHEN** both repositories and the shared change have been prepared for task 42
- **THEN** both checkouts are on their own local `ai/task-42` at their respective saved SHAs, and OpenSpec discovers one `task-42` change from the task root
- **AND** the task enters `SPEC_DRAFTING` without a Codex run, execution of verification commands or a push to either remote

#### Scenario: The service container is recreated

- **WHEN** the operator recreates the Compose service with the same database and workspace storage
- **THEN** the original task directory, saved bases, checkouts and shared change remain available

### Requirement: Recover partially prepared work

On restart or accepted retry, harn SHALL reuse each recorded branch and SHA and complete the missing work for the same task. If a recorded commit cannot be recovered, preparation SHALL fail with the affected alias and SHA.

#### Scenario: Restart after the first checkout

- **WHEN** harn restarts after preparing the first of two projects, the remote branch has advanced, and a newer task is waiting in `NEW`
- **THEN** it resumes the original task first, uses the first project's saved SHA and prepares the second project
- **AND** it completes the same workspace and shared change once

#### Scenario: An operator fixes a missing setting

- **WHEN** a member retries after the operator supplies a missing verification command for the second project
- **THEN** preparation reads the correction, reuses any recorded branches and SHAs, and advances the same task to `SPEC_DRAFTING` when all checks pass

#### Scenario: A saved commit cannot be checked out

- **WHEN** the recorded commit is absent from the local copy and cannot be fetched on recovery
- **THEN** the task enters `FAILED` and the failure identifies the alias and saved SHA even if the remote has a newer tip

### Requirement: Report the preparation failure

harn SHALL persist a preparation failure with state `FAILED`, stage `PREPARING`, a member-readable reason and the project alias when known. It SHALL queue the failure for delivery to the task's original topic and expose it as the latest execution failure in `/details`.

#### Scenario: The second repository fails

- **WHEN** the first project is ready and the second project's clone fails
- **THEN** the original topic receives the second alias and reason, `/status` shows `FAILED` and `/details` identifies `PREPARING` and the same failure

#### Scenario: A workspace-wide failure is reported after restart

- **WHEN** harn fails to create the task directory and restarts before Telegram receives the notification
- **THEN** it delivers the queued reason to the original topic with the task ID and stage, and the latest failure has no project alias

### Requirement: Announce the handoff to automatic drafting

When preparation commits the transition to `SPEC_DRAFTING`, harn SHALL log the task ID and the transition from `PREPARING`, and queue one notice for the task's original topic. The notice SHALL explain that the workspace is ready and the task is queued for automatic drafting.

#### Scenario: The workspace is ready after a retry

- **WHEN** the last checkout and shared change are ready and the retried preparation succeeds
- **THEN** the service log identifies the task and both states, and its topic receives the handoff explanation

#### Scenario: Delivery is interrupted

- **WHEN** harn commits the handoff and restarts before the notice is sent
- **THEN** the pending notice is delivered to the original topic
- **AND** replaying the completed preparation cannot queue a second notice

### Requirement: Diagnose a remote reference lookup failure

When preparation cannot resolve a remote ref, harn SHALL identify the alias, `git ls-remote`, transport selected by harn (SSH or HTTPS), credential-free target address, requested branch or `HEAD`, and a reason supported by Git or SSH. The failure log, topic notification and active failure in `/details` SHALL carry the same diagnostic. Persisted and displayed diagnostics MUST exclude credentials, private key material and unfiltered subprocess output.

#### Scenario: The meta-repository is readable but a Bitbucket project is inaccessible

- **WHEN** the meta-repository was fetched over SSH, the catalog lists a Bitbucket project by HTTPS URL and the lookup for that project reports a missing or inaccessible repository
- **THEN** the diagnostic identifies SSH and the target project's `git@ssh.bitbucket.org:<workspace>/<repo>.git` address, alias and requested ref
- **AND** it directs the member to check both the project path and read access for the configured SSH identity when the provider leaves those causes ambiguous

#### Scenario: SSH reports a specific failure

- **WHEN** SSH reports `Permission denied (publickey)` for the lookup
- **THEN** the diagnostic reports SSH authentication failure and directs the member to check the identity used by the service
- **WHEN** SSH instead reports host key verification failure
- **THEN** the diagnostic identifies host verification and directs the member to check the service's trusted host keys

#### Scenario: A lookup uses HTTPS

- **WHEN** harn selects HTTPS for a GitHub project and the server rejects HTTPS authentication
- **THEN** the failure identifies HTTPS, the credential-free GitHub project address and the authentication error

#### Scenario: A reachable project lacks the requested branch

- **WHEN** the lookup completes successfully but returns no match for the requested branch
- **THEN** the diagnostic names the missing branch, the transport and the project where it was looked up

#### Scenario: Git returns an unfamiliar error

- **WHEN** the lookup exits with an unrecognized error, including stderr that may contain credentials
- **THEN** the diagnostic gives the Git exit code and a safe summary stating that the cause could not be determined
- **AND** credentials from the subprocess output are absent from SQLite, logs and Telegram

### Requirement: Preserve prepared Bitbucket workspaces across transport changes

harn SHALL accept supported Bitbucket SSH and HTTPS origins for the same registered workspace and slug without replacing the saved branch or commit. Publication MUST reject a different repository, URL rewrites or a divergent push URL.

#### Scenario: Enable the token after preparation
- **WHEN** a prepared checkout still names its original SSH origin
- **THEN** publication and rebase can use HTTPS without preparing the task again

#### Scenario: Replace the checkout remote
- **WHEN** the origin points to another repository or the effective push URL differs
- **THEN** preflight blocks publication before any push

### Requirement: Explain Bitbucket HTTPS failures safely

harn SHALL identify the affected repository, transport and Git operation in logs and task failure details. It SHALL distinguish recognized authentication, access, missing branch and network errors without reproducing raw diagnostics.

#### Scenario: Authentication fails
- **WHEN** Bitbucket rejects authentication during preparation
- **THEN** the failure identifies HTTPS and directs the operator to check HARN_BITBUCKET_API_TOKEN and repository permissions

#### Scenario: Network failure
- **WHEN** the connection fails or times out
- **THEN** the failure describes a connectivity issue without claiming a branch is absent
