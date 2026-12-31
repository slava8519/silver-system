# Summary and Cycle Closing

## Closing a Period

1. Find the plan via `plan-list --match "title" --limit 5` and preview `plan-close PLAN --limit 5` (**`draft` plans are rejected** with `ConflictError` — run `plan-activate` or `plan-delete` first). Continue `truncated=true` via `--offset`, checking all tasks, milestones, dates, and `revision` (empty `completed` means no completion date is recorded). Stop here if only a summary was requested.
2. When instructed to close the cycle, run `plan-close PLAN --apply REV` using the preview revision (closes the entire plan, including rows beyond the previewed page). Re-preview on conflict against owner intent; verify `status="closed"`, `closedAt`, and `ops` ID.
3. For a past period query `plan-show PLAN --task TASK`, citing plan `path` and `snapshotLine`; compare against live dates via `task-schedule TASK` citing current path and field line.
4. For the next cycle create `plan-create "title" --period YYYY-Q[1-4] --status draft --request-id KEY` or transfer unfinished work via `plan-carryover` below.

## Quarter Carryover

`plan-carryover SOURCE --period YYYY-Q[1-4] (--title "New Plan" | --target-plan DRAFT) [--selection-json PATH|-] [--exclude-status STATUS] [--request-id KEY] [--preview|--token TOKEN]` copies selected objectives, KRs, and unfinished tasks from a `closed` or `active` plan into a new or existing `draft` plan:

- Allows selecting even `excluded` source objectives/KRs (`exclusion` is cleared in the target `draft`).
- Filters out completed tasks using `completed`, `terminalState`, `resolution`, `statusGroup`, `status`, and `Archive/` location.
- Leaves the source plan (`CYCLE_SEAL`, `SNAPSHOT_*`, history) untouched; carried tasks in `Tasks/*.md` keep their IDs; criterion definitions copy cleanly without measurements, readiness estimates, or resolutions; target `planOrder` is populated. Always inspect `--preview` before confirming with `--token TOKEN`.

## Acceptance, Cancellation, and Cascade Close

Define decision scope first. For a single card fetch fresh `revision` from `gantt-row TASK`, `show PROJECT --brief`, or `okr-show KR`; these three commands **write immediately** without cascading:

- `resolve-item task TASK --revision REV --resolution STATUS --date DATE`
- `resolve-item project PROJECT --revision REV --resolution STATUS --date DATE`
- `okr-criterion-resolve KR CRITERION --revision KR_REV --resolution STATUS --date DATE`

Pass actual decision date (`YYYY-MM-DD`) and evidence via `--source PATH --line N --quote "quote"`. `accepted_by_stakeholder` requires both stakeholder evidence and `--reason "reason"` (yields 100% while preserving prior measurements/estimates). `cancelled` preserves factual data and excludes the row from calculation — check weight redistribution and [OKR totals](../SKILL.md#how-to-recalculate-okr). For `measured`, verify factual completion (or return to measurement scoring for criteria). Without a source for cancellation/factual completion, pass `--reason "owner words" --owner-confirmed` only after explicit confirmation.

For joint closing, preview first, e.g., `close-cascade project PROJECT --revision REV --resolution measured --date DATE --source PATH --line N --quote "quote"` (`task` and `key_result` are also supported). By default the cascade includes linked tasks, subtasks, applicable projects, and criteria (`--task ID` **adds** tasks; inspect `--no-tasks`, `--no-project`, `--no-criteria` on preview; `--force-project` requires explicit decision to close a project with other open tasks).

Show affected items, already-closed/skipped rows, warnings, and consequences; after confirmation re-run with `--apply <cascadeRevision>` and stable `--request-id <ID>` preserving target revision and decision arguments (scope/version changes require a new preview and approval). Verify `projectsUpdated`, `tasksUpdated`, `criteriaResolved`, `operation` (`opId`, `status`, `requestId`), and Gantt rows. On unknown outcome or `applied_pending_history`, never retry with a new key — inspect cards and run `ops list` / `ops recover`. Closed-plan KRs keep prior totals; close active tasks in their current context.

To undo cascade close, OKR/plan mutations (`okr.create`, `okr.delete`, `okr.rename`, `okr.move`, `okr.order`, `okr.weights`, `okr.criterion_rename`, `okr.criterion_delete`, `plan.scope`, `plan.activate`, `plan.rename`, `plan.delete`, `plan.carryover`, `gantt.outcome`, `task.readiness`), or cycle close (`plan.close`):
1. Take `operation.opId` from the response or locate via `ops list` / `ops show <op_id>`.
2. Preview `ops undo <op_id>` (`canUndo`, `previewRevision`, `conflicts`, `entryCount`). For `plan.close`, preview runs a domain guard: if later `op_log` entries touch the plan/cards or revisions/snapshot counts drifted externally, `conflicts` lists blocking `op_id`s (undo top-down); when clean, undo strips `CYCLE_SEAL`, `## Итог цикла`, and `SNAPSHOT_*` and restores `status="active"`.
3. Apply only when `canUndo=true` via `ops undo <op_id> --apply <previewRevision> --request-id <ID>`. On conflicts (edited files, incoming links, new open subtasks, KR measurements, or closed plan), show `conflicts` without forcing; personal operations (`People/`) can be undone only in the authorized dashboard (`#ops`).
4. On `applied_pending_history`, never retry with a new key — check cards and reconcile via `ops recover`.
5. To redo an undone operation (`ops.undo`), preview `ops undo <undo_op_id>` and then `--apply <previewRevision> --request-id <ID>`.
