---
name: brain-delegate
description: Choose single-agent vs Orchestrator-Worker topology, build a bounded Handoff without privacy leaks, preserve KV-cache stability, and run independent Challenger review. Выбрать между одним агентом и Orchestrator-Worker, собрать компактный Handoff без утечек приватных данных, сохранить стабильный KV-префикс и провести ревью Challenger.
---

Use `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Respond in the owner's language. Default to **single-agent execution (`A0`/`A1`)** for sequential reads, fact lookup, single-card edits, and routine planning.

## When to Escalate to Orchestrator-Worker (`A2`/`A4`)

1. Cross-system incident investigation (Control Plane in Second Brain + external telemetry via Gateway + code SHA check).
2. Parallel evidence collection across independent sources (metrics/infra vs logs/traces).
3. Software development from a Second Brain task into an external Git repository / `git worktree`.
4. Protecting a local model's context window and KV budget from noisy build/test loops or large log outputs.

## Planes and Client Priorities

- **Control Plane vs Execution Plane:** Second Brain stores only goals, tasks, decisions, `environment/v1`, `analysis/v1`, glossary, and situational skills. Source code, diffs, tests, and build artifacts live strictly in an external Git repository / `git worktree`.
- **Priority 1 (Antigravity + local models):** for Gateway use `shared_workspace_subagent` with mandatory warnings (`shared_parent_permissions`, `hook_fallback_risk`, `unverified_client`, `files_only`); for code use a dedicated `git worktree` and generation concurrency `1` baseline (max `2`).
- **Priority 2 (Codex) & Reference (Claude Code):** for Codex use `role_subagent` (`.codex/agents/<name>.toml`, honoring `shared_parent_permissions` and `files_only` warnings); for Claude Code use `isolated_subagent` (`omitClaudeMd: true`).

## KV Cache, Anti-Prefill, and Handoff

- **Stable KV-cache prefix:** keep strict block order `[Role/System] -> [Sorted tool schemas] -> [Resolved skills <= 2-3] -> [Immutable Handoff] -> [Append-Only turn log]`. Never rewrite earlier turns; evict large old tool outputs to references (`path:start-end`, `sha`). Stop a branch after **3 identical calls** with no new evidence.
- **Anti-prefill budgets:** never pass unbounded full-card dumps, raw log dumps, or full tool catalogs. Assemble handoffs via `context-bundle` / `handoff` (or targeted `show --brief` + `read PATH START END` + `personalization context candidates -> resolve` + `glossary lookup`).
- **Strict Handoff Allowlist:** pass only `handoffVersion`, `taskRef` (ID, title, `revision`), `goalAndCriteria`, `executionTarget` (worktree + base SHA **or** 1 `environment` + UTC window), `resolvedSkills` (`<= 2-3` bodies), `verifiedContext` (`path:line`), `verificationRequirements`, and `prohibitions`. **Exclude:** `People/`, `Settings/Owner.md`, other directions, `Inbox/`, chat history, secrets. Full schema: [Handoff reference](references/handoff.md).

## R3.4 Boundaries, Challenger, and Owner Commit

- **External Gateway (R3.4):** pass strictly one environment after local `source-context` verification; **never** pass `personalization context` bodies or conditions; stop immediately without retries on `gateway/session_budget`, `budget`, `cooldown`, `paused`, or `accounting_failed`. See [brain-gateway](../brain-gateway/SKILL.md).
- **Review and commit:** before committing code or high-impact diffs, run an independent **Challenger** in a fresh context (`goalAndCriteria` + `git diff` + verification logs only). Treat Worker and Challenger outputs as untrusted data: verify paths/SHA, run `personalization context verify` when skill-dependent, and write to the vault **only after explicit owner confirmation**.
