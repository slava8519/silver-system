---
name: brain-dev
description: Orchestrate software development from a Second Brain task into an external Git repo/worktree with independent Challenger review and owner-confirmed vault updates. Организовать разработку фичи или исправления из задачи Second Brain во внешнем Git-репозитории/worktree с ревью Challenger и фиксацией по подтверждению владельца.
---

Use `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Respond in the owner's language. This skill links a Control Plane task (Second Brain) with Execution Plane code changes (external Git repo / `git worktree`). Follow delegation, KV-cache, and Handoff rules in [brain-delegate](../brain-delegate/SKILL.md).

## End-to-End Development Loop (5 Stages)

1. **Task Intake & Context Assembly (Control Plane):**
   - Confirm target card (`task` / `project` / `note`), its `revision`, and linked decisions.
   - Run [situational skill selection](../brain-personalize/references/context-skills.md) (`prepare` for planning, `analyze` for debugging/review, `change` for contract/card updates) and `glossary lookup` (`dataOnly: true`) when applicable.
   - Gather bounded context with `context-bundle` / `handoff` or `show ID --brief` + `read PATH START END`; zero `People/`, `Settings/Owner.md`, `Inbox/`, or unbounded full-card dumps.
2. **Handoff & Execution Plane Setup:**
   - Identify the external Git repository, base branch, and exact base `SHA`; create an isolated `git worktree` (never store source code inside the vault).
   - Build an immutable Handoff with `goalAndCriteria`, `resolvedSkills` (`<= 2-3` modules), and native repository `verificationRequirements`.
3. **Worker Execution (Fresh Context):**
   - Enforce **plan-first** before editing files, minimal diff with zero unrelated refactoring, and full native verification gate (tests, type checks, linters).
   - Return only a compressed report: modified paths, resulting `SHA`, exact verification commands/counts, and residual risks.
4. **Independent Review (Challenger):**
   - Run in a fresh context without Worker reasoning traces.
   - Audit `goalAndCriteria`, `git diff`, edge cases, privacy/security boundaries, and actual verification outputs; issue `accept` or `changes_required` with `path:line`.
5. **Acceptance & Second Brain Commit:**
   - Independently verify `SHA` and changed paths, run `personalization context verify` if skill-dependent, and present a concise summary to the owner.
   - Update the Second Brain task/project card **only after explicit owner confirmation**. Full checklist: [dev-loop reference](references/dev-loop.md).
