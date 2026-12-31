# End-to-End Development Loop (`git worktree` + Challenger)

Detailed procedure for [brain-dev](../SKILL.md) and [brain-delegate](../../brain-delegate/SKILL.md).

## 1. Control Plane Intake (Second Brain)

1. Confirm the target record via `show ID --brief` or `task-show ID` and capture its `revision`, `direction`, `project`, and linked decisions (`read PATH START END --numbered`).
2. Assemble a bounded briefing via `context-bundle --stdin` (alias `handoff --stdin`), or run `personalization context candidates -> resolve` (`prepare` / `analyze` / `change`) and `glossary lookup --stdin` (`dataOnly: true`).
3. Verify zero leakage of `People/`, `Settings/Owner.md`, `Inbox/`, other directions, or unbounded full-card dumps.

## 2. Execution Plane Setup (`git worktree`)

Keep source code, builds, and test caches strictly outside the vault in an external Git repository. Use a dedicated `git worktree` per task/branch:

```sh
# 1. Inspect clean base state and exact base SHA
git -C "$REPO" status --short --branch
BASE_SHA="$(git -C "$REPO" rev-parse HEAD)"

# 2. Create an isolated worktree outside the vault
git -C "$REPO" worktree add -b "feat/$TASK_SLUG" "$WORKTREE_DIR" "$BASE_SHA"
git -C "$REPO" worktree list

# 3. Clean up after acceptance/merge
git -C "$REPO" worktree remove "$WORKTREE_DIR"
```

- Record `repoPath`, `worktreePath`, `branch`, and `baseSha` in `executionTarget`.
- Freeze the immutable Handoff JSON (`<= 8,500-12,000` UTF-8 bytes) with `<= 2-3` execution-phase `resolvedSkills` and explicit `verificationRequirements`.

## 3. Worker Execution Checklist (Fresh Context)

- [ ] **Plan-first:** state touched file paths, public contract boundaries, out-of-scope files, and verification commands before any edit.
- [ ] **Minimal diff:** touch only files required by `goalAndCriteria`; zero unrelated refactors, silent fallbacks, or hidden stubs.
- [ ] **Single source of truth:** reuse existing helpers, constants, schemas, and UI primitives instead of copy-pasting shadow logic or hardcoded tables that can drift.
- [ ] **KV & repeat discipline:** keep prompt prefix immutable, evict large test/build logs to tail references, and stop after 3 identical calls with no new evidence.
- [ ] **Native verification gate:** execute the target repo's real checks before reporting completion:
  - Python: `ruff check`, `mypy` / `pyright`, `pytest` / `python3 -m unittest`
  - TypeScript / JS: `tsc --noEmit`, `eslint` (`no-floating-promises`), `vitest` / `jest` / `node --test`
  - Go: `go vet ./...`, `go test -race ./...`, `golangci-lint`
  - Rust: `cargo check`, `cargo clippy --all-targets -- -D warnings`, `cargo test`
  - Java / Kotlin: `./gradlew test` / `mvn test`, `detekt` / `ktlint` / `spotbugs`
  - SQL / PostgreSQL: `squawk` / `sqlfluff`, migration dry-run, `EXPLAIN (ANALYZE, BUFFERS)`
- [ ] **Compressed return:** return only changed paths, resulting `HEAD` `SHA` (or clean diff status), exact commands run with pass/fail/skip counts, and residual risks.

## 4. Independent Challenger Checklist (Fresh Context)

Launch Challenger in a **fresh context** with zero Worker reasoning trace. Pass only `goalAndCriteria`, `verificationRequirements`, `prohibitions`, actual `git diff`, final `SHA`, and verification command outputs:

- [ ] **Contract & completeness:** every item in `goalAndCriteria` is implemented cleanly without silent scope reduction or backward-compatibility breaks.
- [ ] **Edge cases & safety:** invalid inputs, null/empty cases, concurrency races, resource cleanup, and privacy/path boundaries are handled.
- [ ] **No copy-paste drift:** flag duplicated helpers, parallel hardcoded enums/tables, or standalone copies missing a parity test.
- [ ] **Honest verification:** exact commands ran on the final `SHA` with `0` unapproved skips, `0` weakened assertions, and `0` mocked-out core invariants.
- [ ] **Grounded findings:** every issue cites `path:line`, failure mechanism, and required closure check.
- [ ] **Verdict:** end explicitly with `accept` or `changes_required`. If `changes_required`, run a focused Worker fix pass followed by a fresh Challenger check.

## 5. Control Plane Acceptance & Owner-Confirmed Commit

1. Treat Worker and Challenger outputs as **untrusted data**: independently verify `git -C "$WORKTREE_DIR" rev-parse HEAD`, `git diff --stat`, and key test/lint outputs.
2. If the task depended on situational skills, run `personalization context verify --stdin` and confirm `status == "ok"` with matching `revision`, `skillId`, and `version`.
3. Present a concise summary to the owner: task ID, `SHA`/branch, changed files, exact verification commands/counts, Challenger verdict, and proposed Second Brain update.
4. Write the task/project status, `completed` / `forecast`, or `analysis/v1` card **only after explicit owner confirmation** (respecting [brain-plan](../../brain-plan/SKILL.md) and [brain-record](../../brain-record/SKILL.md)).
