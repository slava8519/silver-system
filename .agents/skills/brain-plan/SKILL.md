---
name: brain-plan
description: Manage tasks, plans, Gantt charts, OKRs, readiness, weights, metrics, delivery months, reports, schedules, manual edits, and cycle closing. Задачи, планы, Гант, OKR, готовность, веса, метрики, месяц сдачи, отчёт, сроки, ручные правки и закрытие циклов.
---

Run commands via `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Respond in the owner's language. Stop on denial; never edit Markdown or state files manually. The agent interprets utterance and estimate semantics; core validates links, `literal_span`, `date_basis`, `workEventId`/`sources`, `period`, `entryKind`, statuses (`unknown`), and protection of manual entries.

For a confirmed target (`task`, `plan`, `objective`, `key_result`, or `gantt_group` by `cardId` of a card with `stored: true`), run [situational skill selection](../brain-personalize/references/context-skills.md) (`answer`, `analyze`, `prepare`, `create`, `change`) before computing or editing. Scope task selection to the task across multiple plans; closed plans rely on their snapshot (live skills never alter history); run `verify` before dependent writes.

`--stdin` JSON (`personalization context`): `candidates` uses `{"target":{"kind":"task","id":"ID"},"operation":"change","audience":"owner","purpose":"owner"}`; `resolve` adds `"revision":"<64-hex>"` and `"votes":{}` (never an array). On schema errors (`invalid_fields`, `invalid_decisions`), `rc != 0`, or `conflict`/`uncertain`/`needs_review`/`damaged`/`over_budget`, **stop before writing** (fix JSON or ask the owner; proceed on `none`/`disabled`). For multi-agent decomposition or external Git/worktree software tasks see [brain-delegate](../brain-delegate/SKILL.md) and [brain-dev](../brain-dev/SKILL.md).

## How to Recalculate OKR

Start with `okr-progress --details calculation --match "Plan Title" --limit 30` (or by ID; `--as-of YYYY-MM-DD` cuts off at `min(as_of, today)`; use `plan-list` on ambiguity). On `truncated`, continue with the plan ID and `--offset` from `nextOffset` keeping filters identical. Verify `planId`, `status` (`draft|active|closed`), `period`, `historical`, `closedAt`, and `hierarchyRecorded`; evaluate a closed period from its snapshot.

Distinguish `summary`, contributions via `effectiveWeight`, `progress.readinessBasis` (no `workEstimate` fallback on metric KRs), readiness, completion, due date, and thresholds (`met`, `criteriaMet`). Verify quotes with `read`/`read-batch` at `source.line`. Details: [plans reference](references/plans.md#okr-calculation-and-gantt-updates) and [readiness basis](references/okr-progress.md#how-readiness-is-calculated).

## Other Operations

- [Plans, `draft|active|closed`, `period`, `plan-activate`, `plan-rename`, `plan-delete`](references/plans.md). Task counts: `plan-summary`.
- [Initiatives and metrics](references/gantt.md#initiatives-and-metrics), [`krKind` (`monthly_metric`/`quarterly_metric`/`deadline`) and due dates](references/gantt.md#objective-or-kr-due-date), [monthly report and `?draft=1`](references/gantt.md#monthly-report) via `gantt-report PLAN`.
- [Due date, forecast, and history](references/schedule.md#how-to-change-a-date), [dependencies](references/dependencies.md), [Gantt and edits](references/gantt.md), [closing, `plan-carryover`, `ops undo`](references/cycles.md).
- [Readiness estimates](references/readiness-estimates.md), [objectives, `okr-create`, `okr-move`, `okr-order`, `okr-delete`](references/okr.md), [criteria, `okr-weights`, `--display-note`](references/okr-progress.md). Formal boolean criterion "Target: Yes" on a `deadline` KR is forbidden.
- [Standalone KR](references/gantt.md#standalone-kr-outside-a-plan) by ID without `--plan`. Use one task card across plans.
- [My team](../brain-person/references/teams.md) via `owner-context`; [reconcile briefs and history](../brain-vault/SKILL.md#reconcile-all-briefs-and-history).

## How to Update Gantt

Check processed Inbox items, originals, history, and manual decisions. For a [shared event](../brain-intake/references/queue.md#one-fact-and-multiple-projects), check every affected task and count one ID once across plans. On a new fact, [update readiness with a citation](references/readiness-estimates.md#record-and-verify) (`workEventId`, `sources`), even after a manual estimate. Without new facts keep existing values and do not ask for dates; ask only about an unresolved conflict or owner decision. Revisions, `--owner-confirmed --reason`, previews, and cascade rules: [plans reference](references/plans.md#okr-calculation-and-gantt-updates) and [cycle closing](references/cycles.md#acceptance-cancellation-and-cascade-close).
