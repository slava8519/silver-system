# Plans and Tasks

Run subcommands with `second-brain --vault "$VAULT" --json`. On `truncated=true`, continue with `--offset` from `nextOffset` (or advance by the returned item count if no cursor exists) with unchanged filters. Re-read affected cards on revision mismatch.

When a decision depends on "me" or "my team", read `owner-context --limit 5`; for task delegation match members with confirmed task roles, checking separate evidence for availability and assignment. See [team membership and sources](../../brain-person/references/teams.md).

## Task Counts and Statuses

Start with `plan-summary PLAN`. A single `active` plan is auto-selected; `draft` plans do not cause selection ambiguity (if 0 active exist, the error lists drafts and suggests `plan_id` or `plan-activate`). Plan statuses: `draft | active | closed` (open plans without explicit `status` default to `active`; `CYCLE_SEAL` always yields `closed`). Filter with `plan-list --status draft|active|closed --include-counts` (largest active: `--status active --include-counts --limit 1`). `taskCount` counts unique links including missing cards.

Period metadata uses `period` (`YYYY-Q[1-4]`) and optional `start`/`end` (`YYYY-MM-DD`, `start <= end`), independent of plan title. On `draft`, `baselineComposition` diff is hidden (`addedCount=0`, `removedCount=0`).

- `byKind` reports counts and confirmed completions by kind including milestones (`unknown` = missing kind). State denominator, filters, duplicates, gaps, and `readyWithoutCompleted`; reconcile `uniqueTasks = completed + withoutCompleted + missing` (`excludedCompleted` is included in `completed`). Cite summary fields and plan ID (a plan line proves only its title/ID).
- List exclusions via `plan-summary PLAN --include-exclusions`, checking `id`, `exclusion.kind`, and `reason` in `excludedWork.items` (page via `excludedWork.nextOffset`). Distinguish task exclusion, parent-branch exclusion, and cancellation; a task excluded in one branch may still count in another.
- In `plan-summary` and `plan-show`, `--direction`, `--project`, `--objective`, and `--result` intersect before pagination (using the task's direction even when linked to another direction's KR). `uniqueTasks` spans all pages; `completed` counts by completion date; `withoutCompleted` includes `readyWithoutCompleted` (100% ready without completion); `excluded` remain in scope. Explicit statuses appear in `taskStatuses` and `withoutStatus`: canonical codes (`active`, `planned`, `on_hold`, `done`, `cancelled`) and exact legacy codes map to `statusGroup`/`terminalState`, whereas free-text notes keep original text with `statusGroup: "unknown"` (`terminalState: null`) and stay open/visible in all plans, `offplan-gantt`, and `work-suggestions`. `taskStatusesOmitted` signals an incomplete breakdown.
- If `complete=false`, report gaps, duplicates, or invalid dates; on `unresolvedMembership`, state how many links lack project/direction. Closed plans use the closing snapshot. A summary suffices for totals; inspect IDs via `plan-show PLAN --limit 20` (`total` = filtered slice, `planItemsTotal` = whole plan).

## Period Projects and Unpackaged Work

Start period project review with `activity-list --view plans --plan PLAN` (`projectCounts.distinct` counts unique IDs; `withTasks`, `explicit`, and `krContext` overlap). Check `missingCards`, `missingTaskCount`, and `hierarchyRecorded`. Verify composition via `activity-list --view projects --plan PLAN` paging `planLink`; without recorded hierarchy, KR context may be unknown.

- `offplan-gantt --direction ID --include-standalone` shows projects and standalone tasks outside active plans (projects only by default; add `--include-completed` for closed items).
- `work-suggestions --direction ID --plan PLAN --limit 10` suggests creating projects and linking to active KRs; present suggestions with evidence and apply only after confirmation.
- `unpackaged-activity --direction ID --plan PLAN --start YYYY-MM-DD --end YYYY-MM-DD` lists activity outside KRs (dates optional).

## Search and Create

Search via `task-list --match "title part" --limit 5` (add `--project ID` or `--direction ID` when known; resolve project ID via `list --type project --match "title" --limit 3`; plans via `plan-list --match "title"`).

`--match` is substring-based; try a distinctive stem or `search "words" --scope task --brief --match-mode all` if inflection misses. Verify project, direction, and scope, use the matched ID, clarify ties, and create a missing task only if instructed.

`task-create "title" --request-id KEY` and `plan-create "title" --request-id KEY` write immediately. Pass `--project`, `--direction`, and `--due` only when warranted; for quarterly plans set `--period YYYY-Q[1-4]` (plus optional `--start`, `--end`, `--status draft|active`; omitting `--status` preserves legacy `creation_hash` and `active` status) so reports rely on metadata rather than title. Answer suggestion requests in chat without writing. Use a fresh key per new request, the same key on retry, verify ID and revision, and inspect state before retrying an unclear write.

## Draft Lifecycle and Renaming

- **Activate draft:** `plan-activate PLAN --revision REV --request-id KEY [--as-of YYYY-MM-DD]` transitions `draft -> active`, freezes `baselineComposition` (active non-excluded KRs per objective) in `Settings/State/plans/<plan_id>.json`, and logs to `ops`. Thereafter `delivery_context` counts `addedCount`/`removedCount` against this snapshot. Closing a `draft` via `plan-close` raises `ConflictError` (activate or delete first).
- **Rename plan:** `plan-rename PLAN --title "New Title" [--period YYYY-Q[1-4]] [--sync-filename] [--revision REV] [--preview|--token TOKEN]` updates `title` (and `period`) on `draft` and `active` plans (forbidden on `closed`). `--sync-filename` renames the `Plans/` file and atomically updates links and state paths.
- **Delete / archive plan:** `plan-delete PLAN --revision REV [--archive] [--preview|--token TOKEN]` (or `record-delete`/`record-archive`) is allowed for `draft` or empty open plans without `CYCLE_SEAL` or snapshots; active plans with history and closed plans are protected. To move unfinished work into a new `draft` use [`plan-carryover`](cycles.md#quarter-carryover).

## Composition and Gantt

For "add to plan if not already present", run `plan-show PLAN --task TASK` with no other filters, checking ID and `status=active`. Stop if present; report `missing` if unavailable. KR linkage also includes the task in the plan; add a direct link on top only if explicitly requested.

Take `revision` from that response or `plan-summary PLAN` for each affected active plan. Always preview first (`--preview`), stopping on `changed=false` (or on `direct=true` / non-empty `links` for "if absent"). After verifying effects, replace `--preview` with `--token TOKEN` and identical arguments (compatibility mode without these flags writes directly on some commands).

| Change | Preview |
|---|---|
| Include existing task | `plan-add PLAN TASK --revision REV --preview` |
| Remove from all KRs and one plan | `plan-remove PLAN TASK --revision REV --preview` |
| Move to another active plan | `plan-remove SOURCE TASK --revision REV1 --target-plan TARGET --target-revision REV2 --preview` |
| Change parent in plan | `plan-parent PLAN TASK --parent PARENT --revision REV --preview` |
| Clear parent | `plan-parent PLAN TASK --clear --revision REV --preview` |
| Unlink from one KR | `okr-unlink KR TASK --revision KR_REV --preview` |

A directly linked task stays in the plan after `okr-unlink`; removing the last link without direct inclusion shows `leavesPlan=true`. To strike through a row instead, use [scope exclusion](okr-progress.md#carryover-to-another-period).

Check direct link, KR links, parent/children, exclusions, milestones, predecessors, and dependents, showing weight and result impact. On transfer, check `targetAlreadyPresent` (existing inclusion is preserved; otherwise a direct link is created without auto-assigning weights or another KR).

For simple additions with empty `links`/`results`/`goals` and identical `before`/`after`, the `plan-add` response suffices (`id`, `taskId`, `token`, `applied=true`, `present=true`, `changed=true`, new `revision`; on `replayed` or unclear status check the row without retrying). For other changes check ID, `revision`, `targetRevision`, `plan-show PLAN --task TASK`, and `okr-progress PLAN --details calculation`; re-read and re-preview on conflict.

Inspect card details via `gantt-row TASK --limit 10` (`--manual` for manual edits). When writing `latest` via `gantt-edit`, pass explicit `"entryKind": "update" | "outcome" | "maintenance"` (`"outcome"` feeds monthly reports; `"maintenance"` is excluded from group summaries without relying on Russian prefixes). Read the hierarchy via `plan-tree PLAN` (preserve `key` order since one task can appear in multiple branches), or a single project via `project-gantt PROJECT --limit 20`.

Explicit project inclusion records an owner decision; verify separately which tasks are selected. [Project plan links](gantt.md#project-and-its-plans) · [Manual edit queue](gantt.md#summary-and-feedback-queue) · [Plan row briefs and history](gantt.md#gantt-row-briefs-and-history)

## Readiness and Dates

Query `okr-progress PLAN` (`--objective OBJ` or `--result KR`; omit plan ID when only one active plan exists). Use `plan-readiness PLAN --review-on YYYY-MM-DD --candidates` for date-based readiness (`laterDirectionEvent` applies to direct direction tasks); `okr-show ID` accepts a KR or objective ID.

Answer "how ready now?" with stored readiness, "estimate" with an evidence-backed proposal, and "update" by writing verified values and re-reading. [Readiness estimates](readiness-estimates.md) · [OKR calculation](../SKILL.md#how-to-recalculate-okr)

Compare dates per task ID, computing calendar-day deltas and stating buffer conditions and unconfirmed events. Check `completed` for completion and `status` for status — readiness, removal, period close, and zero weight never prove completion. For what-if recalculation state excluded IDs and recompute numerator and denominator on the same set.

For point-in-time history call `task-history ID --field all --as-of "YYYY-MM-DDThh:mm:ss+hh:mm"`. Separate agreed due date, forecast, and completion from write time and arrival time; verify baseline, status, and readiness, and use the snapshot for closed plans. [Checking schedule changes](schedule.md#how-to-check-schedule-changes)

## OKR Calculation and Gantt Updates

- In `okr-progress --details calculation` (optional `--as-of YYYY-MM-DD`, cutoff `min(as_of, today)`), check `summary` (`planTasks`, `unlinkedTasks`, `uniqueTasks`, `links`), `planId`, `status`, `period`, `historical`, `closedAt`, `hierarchyRecorded`, and `items[].rowType`. Contribution (pp) = readiness × `effectiveWeight`. After exclusions verify `weight` / `progress.weightSum` when positive, distinguishing reasoned exclusion from zero and missing values; period total is the mean of participating objectives.
- Check [readiness basis](okr-progress.md#how-readiness-is-calculated) in `progress.readinessBasis`: confirmed delivery yields 100%, metric KRs (`monthly_metric`/`quarterly_metric`) use metric score or `null` (never `workEstimate`), and `childValue` keeps the underlying work/KR calculation. Distinguish readiness, completion, due date, and thresholds (`met`, `criteriaMet`). Verify quotes via `read PATH N N` or `read-batch` on stdin at `source.line`.
- Lead with result and evidence; print full IDs once per item (or per row with before/after weights, readiness, and contribution when pairing IDs). State shared units/evidence once, keeping text, path, and line for quotes.
- When updating Gantt, verify `revision` and check unclear writes without retrying. Preview dates, cascade, composition, and plan links first. Pass `--owner-confirmed --reason "..."` only with explicit owner approval (allows sourceless input with non-empty `--reason` for non-`manual` entries; `actor=manual` entries stay protected even with `--owner-confirmed`) while preserving AI authorship. See [cycle closing and cascade](cycles.md#acceptance-cancellation-and-cascade-close) for `close-cascade` (`--apply`, `--request-id`), `plan-carryover`, and `ops undo` (including `plan.close` and `ops.undo`).
