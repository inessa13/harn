# Design

## Context

The preparation worker commits `SPEC_DRAFTING` with a pending topic notice. SQLite has project bases and a queue for text replies, but no Codex thread, run, review snapshot or callback record. The Compose service currently sees the workspace through a host bind mount. The next stage needs Docker to mount the same files into a separate worker. [Proposal](proposal.md)

## Goals / Non-Goals

The orchestrator owns transitions, Telegram delivery, validation and approval. The worker reads the registered sources and edits the one shared change. The durable output of this stage is the approved snapshot in `RECORDING_SPEC`. A subsequent change will record its commit and permanent link in the meta-repository before implementation.

## Decisions

1. **Persist a run before dispatch.** Add a drafting scheduler beside the existing preparation and delivery loops. In a short SQLite transaction, reserve one agent slot and record a unique run ID, task, input, deadline and any prior thread ID. Create a named container using that ID and disable automatic removal. On recovery, reconcile the reservation with the container. Start a reserved or created run, monitor a running one and collect an exited one. A missing container for a confirmed launch fails the stage. Persist terminal state and its pending notification together, then clean up. Reconciliation handles lost responses to Docker and duplicate completions.
2. **Use a narrow runtime adapter.** A `RuntimeRunner` backed by the Docker SDK launches a disposable Ubuntu 24.04 worker with Node 22, pinned compatible Codex and OpenSpec versions, Git, jq, curl, ripgrep, Python and build-essential. Resolve Docker bind sources using the host workspace root. Mount selected checkouts read-only, keep the task-specific `CODEX_HOME` and change writable, and use one fixed task-root path inside the worker. Mount the OpenSpec configuration read-only. Only the orchestrator receives the Docker socket, SQLite and hosting credentials. Use the internal model proxy to attach the upstream API key outside the worker. Confirm the mounts, proxy and CLI contract with the built image.
3. **Distinguish the Codex event stream from its result.** Start with `codex exec --json` and `--skip-git-repo-check` in the shared workspace. Capture the thread ID as soon as reported and persist it for `codex exec resume <thread_id>`. Keep output and result metadata per run. Require a successful exit and a stage-schema result containing either a nonempty set of questions fitting one Telegram message or a ready-for-review summary. Validate required artifacts and run OpenSpec strict validation before producing a review. Keep infrastructure failures and validation errors attributable to the run.
4. **Deliver from durable records.** Extend the notification queue to support a prompt, snapshot document and inline keyboard. Bind each outbound item to its task and question or revision, retain sent message IDs, and support redelivery after restart. For a long summary, send it first and attach the approval control to the snapshot document. A reply to a current question or review presentation is actionable only in the originating topic and from an allowlisted member. Route commands through the existing command handler. Commit the input, Telegram update ID and state transition atomically. This lets one waiting task release the slot while another task runs.
5. **Approve immutable files.** After the worker exits, take a private copy of the complete shared change. Accept regular files under that change, reject links escaping the snapshot, and validate that exact copy in its OpenSpec context. Package relative paths and bytes into one immutable archive, store its SHA-256 digest, bytes, summary and increasing revision number. Derive delivery and the later meta-repository write from the saved archive. Use an opaque callback identifier mapped to the task, revision and full hash in SQLite. Check current state, group, topic, message, authorized actor and binding on every callback. Feedback invalidates the binding in the same transaction that schedules the continuation. Approval records the actor, time and snapshot reference once.

## Risks / Trade-offs

- Telegram can accept a send just before its acknowledgement is lost. Persist one logical question or revision and make stale or repeated interactions harmless. Keep cleanup tracking for sent documents and prompts.
- Mutable files could diverge from the version members saw. Validate, display, approve and later record the same saved bytes. Test redelivery after editing the working directory.
- A timed-out container could keep writing while a retry starts. Stop and reconcile that run before releasing its workspace to another writer.
- A failure before Codex emits a thread ID cannot resume a thread. Retry the stored initial input in a new run. If a thread ID exists, resume it with the pending request and the workspace from that task.

## Migration Plan

Add drafting records alongside the existing task, update and preparation-event tables. Preserve previous bases and failures. Start existing `SPEC_DRAFTING` tasks with no run only after an authorized `/retry` in their topic and update any undelivered handoff text from the previous release. Roll out the worker image and proxy with the scheduler. Before rollback, stop scheduling and reconcile active containers. Preserve SQLite and workspace storage so the drafting-capable release can resume runs and pending reviews.
