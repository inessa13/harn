## MODIFIED Requirements

### Requirement: Guard the post-publication rewrite

Only for a confirmed rebase of a published `DONE` project with a passing check on the candidate, harn SHALL permit a single-ref Git push to the registered repository with `--force-with-lease=refs/heads/ai/task-<id>:<expected-full-sha>`. The lease MUST name the confirmed full SHA of that branch before replay, including when the input came from an external push. harn MUST NOT use unconditional force, an implicit lease, a different ref or a fallback push.

#### Scenario: Update the existing PR
- **WHEN** harn rechecks the authorized PR, both tips and the independently verified candidate immediately before the write
- **THEN** it sends only the tested SHA to the exact task ref through the isolated publication transport
- **AND** it confirms the remote tip and the selected PR head before recording success, preserving its number, URL, target and description

#### Scenario: A concurrent change wins
- **WHEN** the branch moves or disappears between the final inspection and the push
- **THEN** the lease prevents replacement or recreation and harn reports the mismatch without changing the expected SHA or attempting a merge

#### Scenario: The host rejects rewriting
- **WHEN** permissions or branch protection deny the leased update
- **THEN** harn reports the refusal safely and cannot switch credentials, weaken protections or open a replacement PR

#### Scenario: Manual change followed by replay
- **WHEN** the confirmed external input needs replay
- **THEN** only a lease on that external SHA permits the tested rewrite
