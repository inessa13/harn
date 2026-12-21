# Tasks

## 1. Unify repository resolution

- [x] 1.1 Define `GitProvider` and plain repository, branch, PR and error values. Run shared contract tests for supported HTTPS and SSH identities, optional `.git`, invalid paths, unsupported hosts and credential-bearing URLs.
- [x] 1.2 Route preparation through the provider resolver and existing Git transport. Extend `tests/test_preparation.py` to cover mixed hosts, explicit `develop`, remote HEAD, missing refs, safe errors and reuse of saved bases.
- [x] 1.3 Use the meta-repository provider for approved commit permalinks. Run `tests/test_recording.py` for both hosts, explicit and default branches, exact snapshots and lost push responses without API credentials.
- [x] 1.4 Update `docs/workspace.md` with provider identity and transport examples. Check that the documented GitHub HTTPS and Bitbucket SSH forms resolve to their expected identities and links.

## 2. Configure independent API access

- [x] 2.1 Add secret settings and orchestrator-only Compose variables for GitHub and Bitbucket Cloud. Test neither, either and both providers configured, and verify missing credentials fail only the API operation requiring them.
- [x] 2.2 Construct provider-specific HTTP clients with bounded timeouts and safe error mapping. Test authorization isolation, redacted logs and exceptions, denied access, throttling, redirects and untrusted pagination URLs.
- [x] 2.3 Update `.env.example`, README setup and `docs/staging.md` with per-provider API and separate Git permissions. Check `docker compose config --quiet` with test values and verify no secrets reach workers, the proxy or Git subprocesses.

## 3. Find and open PRs

- [x] 3.1 Implement GitHub.com lookup and creation. Use mocked HTTP contract tests to check source owner, branch, target, state, pagination, description permalink and returned number and web URL.
- [x] 3.2 Implement Bitbucket Cloud lookup and creation. Run the same cases with workspace and slug, source and destination objects, paginated results and Bitbucket response fields.
- [x] 3.3 Exercise both adapters against the same negative cases. Verify fork and target mismatches, duplicate or terminal matches, unreadable pages, malformed responses and lost create responses cannot trigger a blind POST.
- [x] 3.4 Add disposable PR and snapshot procedures to `docs/staging.md` and verify the checklist captures both provider identities, commit links, PR numbers and URLs without tokens.

## 4. Verify provider compatibility

- [x] 4.1 Run `uv run --locked pytest -v` and `openspec validate --all --strict`. Confirm both adapter contract suites and existing catalog, preparation and recording tests pass.

### Live checks skipped by decision on 2026-12-21

The project owner accepted the automated tests as sufficient for MVP-9. Checks 4.2 and 4.3 remain unchecked because neither procedure was run against live providers.

- [ ] 4.2 On disposable branches on each host, record an approved snapshot using that host as the meta-repository. Compare paths and bytes to the saved archive, verify the permanent link and confirm recovery retains one commit.
- [ ] 4.3 Push a disposable source branch using standard Git on each provider. Open one test PR through each adapter, restart the client and repeat lookup. Confirm the same number, URL, branches and approved specification link and exactly one PR per tuple.
