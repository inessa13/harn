# Design

## Context

The approval transaction already binds a revision and archive digest to a task. SQLite also holds the Telegram delivery queue, and the orchestrator already has Git credentials for catalog reads.

## Goals / Non-Goals

Preserve the exact approved bytes in a stable, recoverable Git commit. Stop at the verified transition to `IMPLEMENTING`. Running implementation Codex sessions is outside this change.

## Decisions

- Key the recording row by task and revision. Capture the selected destination on approval or on the first retry of a legacy approval. Record the resolved default branch before proceeding.
- Build the commit in a temporary bare repository and private index. Hash raw ZIP entry bytes and preserve the approved file list. Keep Git and network work outside SQLite write transactions.
- Persist the parent and candidate before push. Use the approval timestamp and stable commit metadata so an interrupted candidate can be rebuilt from SQLite. Require the remote tip advertised to an ordinary push to match the saved parent, then fetch and verify the candidate's reachability and task tree.
- Use the original topic's existing delivery queue. Commit completion and its notification together. A retry preserves the candidate and permits one rebuild if the remote history contains only unrelated advances.

## Risks / Trade-offs

Recovery needs the branch history for reachability checks. Full fetches trade network cost for correctness across restarts and merge histories. A protected branch or a read-only credential surfaces as a recording failure.
