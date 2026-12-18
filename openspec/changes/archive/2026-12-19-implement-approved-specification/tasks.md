# Tasks

## 1. Schedule and recover implementation

- [x] 1.1 Extend the shared queue and recording transaction, test migration, topic retries, model pinning and a single slot.
- [x] 1.2 Restore approved files, run Codex with stage-specific access and document the worker configuration. Exercise resume, dependency installation and local commits in Docker.

## 2. Handle outcomes

- [x] 2.1 Validate reports, isolate Git checks, persist heads and notify the topic. Test two repositories, failure recovery and no changes.
- [x] 2.2 Document Telegram commands and test the hourly-to-daily revision cycle through approval, recording and continued implementation.

## 3. Acceptance

- [x] 3.1 Run full pytest with Docker and openspec validate --all --strict.
- [x] 3.2 Follow the updated staging guide to verify migration, task 3 retry and a new GitHub and Bitbucket task.

### Staging observations (2026-12-18)

- SQLite integrity and comparison with the pre-upgrade backup passed. All 230 tests with Docker and all eight OpenSpec checks passed on the server.
- The topic retry for task #3 started one implementation attempt for v2. The Codex thread, approval digest and specification commit matched the saved revision.
- The agent reported conflicting review labels and entered WAITING_CLARIFICATION. Telegram delivered question 220 in topic 184. The worker was removed and offline Git inspection confirmed both checkouts were clean at their base SHAs.
- The reply to question 220 resumed drafting on the same Codex thread. The v3 archive differs from v2 only in the review label in the delta spec. Telegram delivered summary 223 and approval card 224 in topic 184.
- Approval of v3 created specification commit `bfe7a4bc57eb5e6f93af51cd6f0f61a20c81e1e0` and resumed implementation automatically. Docker reported out-of-memory kills during that attempt.
- Task #4 selected both projects and reached WAITING_APPROVAL in topic 234 with card 239.
- The memory fix passed 232 tests and eight OpenSpec checks on staging. Both running services use image `sha256:cd91a07f262286604282de9b37ef51d4fe1659d96e11576d26c7800b925b4e59`. The application manifest matched the local working tree (`7a89ee36f60d77e24cef49f1bedba5f38da64e9f2728cdb8a069e35bcca78cf6`).
- Retrying #3 on the updated image reached VERIFYING with a documented no-change rationale. Offline Git inspection confirmed clean task branches at both saved bases. Telegram delivered message 244 in topic 184. Docker removed the temporary volume.
- Task #4 v1 was recorded as `967df48c6bceb9463471d707f019754971c574fa`. The task waited for #3 to release the slot and then started automatically. Restarting the orchestrator preserved the implementation run, worker identity, start time and thread. The remote trees for #3 v2, #3 v3 and #4 v1 matched their approved snapshots.
- Task #4 reached VERIFYING and delivered message 247 in topic 234. Offline inspection confirmed clean `ai/task-4` branches, the saved origins, ancestry and two local commits by harn. The final SHAs were `3f5113194d22b165a412c73c1405edc9ee734138` in davo-tools and `79e12a08354b66fa940c05fe4e0f2e06494490df` in personal_site. Neither provider advertised the task branch. Both implementation workers exited successfully and their scratch volumes were removed.
- The agent reported 903 passing tests in davo-tools and 385 in personal_site. Scoped lint passed. Full lint reported pre-existing findings in unchanged files in both projects. The personal_site item remains unchecked in the task's working copy. Independent clean-checkout verification remains outside this change.
