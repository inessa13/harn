# Design

## Context

Intake already commits the task ID, topic, description and alias-to-URL map in SQLite. Polling and reply delivery run independently. The existing delivery queue associates each reply with an incoming Telegram update. Preparation also produces events on startup, when there may be no incoming update. See the [proposal](proposal.md) for the dependency on the Telegram commands change.

## Goals / Non-Goals

The handoff to drafting is a persistent directory with checked-out repositories and a discoverable OpenSpec scaffold. The drafting stage owns the first Codex session, the contents of the proposal and its approval. The verification stage owns pulling the configured image and executing the command.

## Decisions

### Drive preparation from SQLite

Run one preparation loop alongside polling and delivery. On each iteration, select a task already in `PREPARING` first, otherwise claim the oldest `NEW` task by ID. Commit the state transition before network or filesystem work. Execute blocking Git and filesystem operations off the polling loop. The same path handles existing deployments and fresh registrations. A cancellation during shutdown leaves the attempt available for recovery.

Store preparation data per task and alias. Keep the original registered project map for intake and inspection. Resolve the target's branch name and commit together and commit both to SQLite before cloning. A crash before this commit can resolve again. A crash afterwards must recover the saved pair. Recheck the row when saving so an existing pair can never be replaced. Persist the validated image and command with the project for the later verification stage.

### Bind checkouts to the registered repositories

Read one catalog snapshot per attempt for entries still requiring configuration. Match each alias to its registered repository identity. If an alias is missing or now points to another repository, report that alias and ask the operator to restore its entry. For an unresolved base, use the configured target branch or the default branch advertised by the registered remote. Resolve the exact branch ref with Git for both GitHub.com and Bitbucket Cloud. Use the orchestrator's Git credentials only for remote reads. Preserve a credential-free origin URL on disk.

Read verification settings as nonblank strings. This project uses the `develop` branch and Python's test runner.

```toml
[projects.api]
url = "https://github.com/example/api"
target_branch = "develop"
verification_image = "python:3.12"
verification_command = "python -m unittest discover"
```

### Recover around filesystem writes

Give each task its own directory under the configured persistent root. Accept an alias as a checkout path only when it is a single safe directory name inside that task's `repos/`. Create fresh clones in task-owned temporary directories, check out the local branch at the recorded commit and rename a completed checkout into place. On resume, reuse a valid finished checkout or rebuild an interrupted temporary clone. Report a conflicting origin, dirty checkout or unexpected directory at the final path for operator review. Use the recorded commit if the branch has advanced.

Create `.codex/` and a workspace-local `openspec/config.yaml` for the spec-driven schema. Scaffold `openspec/changes/task-<id>/.openspec.yaml` once in that root. The orchestrator can write these two scaffold files directly. An integration test must confirm the project's OpenSpec CLI discovers the change from the task root, including after a restart. Check every checkout, its origin, branch, SHA and clean status, and the shared scaffold before committing the transition to `SPEC_DRAFTING`.

### Keep retry and notification delivery durable

On a preparation error, save `FAILED`, the latest failure details and a pending topic notification in one transaction. Identify each preparation notification by task and attempt so restart cannot queue the same failure twice. Give these events their own delivery identity alongside Telegram-update replies. Reuse the existing delivery and message-tracking paths so the bot retries a failed send and its notifications are eligible for topic cleanup.

Route `/retry` through the existing authorization, addressing and command menu logic. In one transaction, deduplicate the update, conditionally change `FAILED` to `PREPARING` for a preparation failure, advance the attempt number and queue the command reply. The single preparation loop picks up the task. A delivery retry reuses the pending reply. Keep the latest historical failure visible in `/details` until a newer failure replaces it.

## Risks / Trade-offs

- A force-updated remote may no longer serve a recorded object. Use a valid local checkout when available. If the object cannot be recovered, report its SHA so the operator can restore access before retrying.
- The database and workspace live on separate storage paths. Persist the base before modifying the workspace, then verify on-disk results before marking the task ready. This ordering allows recovery after either write.

## Migration Plan

Apply the database additions transactionally on startup and preserve existing task IDs, pending replies and project maps. Before deploying the preparation loop, document and populate the verification fields for pending projects, ensure the orchestrator can read their repositories and mount `HARN_WORKSPACE_ROOT` on persistent storage. With Compose, bind the configured host directory into the service and set its in-container workspace root to that mount. An existing `NEW` task such as task 1 will enter the queue on the first start. To roll back, stop the service and redeploy the preceding commands release with the same database and workspace. That release can still display the saved state. Redeploying preparation resumes incomplete work.
