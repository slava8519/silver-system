# Objectives and Measurable Key Results

For composite conditions, baselines, readiness calculation, and nested work see [criteria, weights, and plan tree](okr-progress.md).

A period plan (`draft | active | closed`) holds objectives, each with its own direction and ID. Choose one of three KR kinds (`krKind`):
- `monthly_metric` — monthly metric (1–3 numeric criteria with `period="month"`, `mode="every"`); no `due`/`dueMonth` delivery date.
- `quarterly_metric` — quarterly metric (`period="quarter"` or `"point"`, `mode="once"`); no delivery date.
- `deadline` — project KR with an agreed delivery date (`due`/`dueMonth`/`dueQuarter`/`proposedMonth`). **Never add a formal boolean "Target: Yes" (`--kind boolean`) criterion to a `deadline` KR** (it is hidden in compact reports and Gantt rows).

When omitted, deterministic `effective_kr_kind(outcome, criteria, kr)` resolves the kind. A KR stores its objective link, unit, optional target, task links, and measurement history.

When planning, check [KR kind and delivery month](gantt.md#objective-or-kr-due-date); define [period, thresholds, and calculation](okr-progress.md#period-measurements) per criterion.

## Create and Link

1. Find the plan via `plan-list --match "title" --limit 5` or create `plan-create "title" --period YYYY-Q[1-4] --status draft --request-id KEY`. Resolve direction via `list --type direction --match "title"`.
2. Create an objective via `okr-objective-create "title" --plan PLAN --direction DIRECTION --request-id KEY`. Create a KR atomically via `okr-create "title" --objective-id OBJ --kr-kind KIND --weight 0.4 --context-project PROJECT --task TASK --outcome-json '{...}' --criteria-json '[...]' --request-id KEY` (also supports `--unit`, `--target`, `--task-ids`, `--owner-confirmed`, `--reason`; omit formal boolean "Target: Yes" on `deadline` KRs). Use a fresh key per request, repeating `--task` per selected task (linked tasks from multiple projects enter the shared Gantt automatically). For commitments without a KR, [add the task to the plan](plans.md#composition-and-gantt).
3. For a standalone KR outside a plan pass `--objective "objective text" --direction ID` instead of `--objective-id`; bind to an objective on owner request via `okr-assign KR OBJ --revision KR_REV`, checking `okr-show KR` and `okr-plan PLAN`.
4. Find existing tasks via `task-list --direction ID --match "title"`. Link to an active-plan KR via `okr-link KR TASK --revision KR_REV --preview`, then replace `--preview` with `--token TOKEN` (standalone KRs write directly with `--revision`). Verify `okr-show KR` and `plan-show PLAN --task TASK`.

## Board and Measurements

- Read `okr-plan PLAN --view objectives --limit 5` (optionally `--objective OBJ` or `--result KR`; other views: `results`, `tasks`, `gaps` showing objectives without KRs, KRs without work, unlinked plan tasks, and missing cards). Reused tasks appear once in the shared Gantt; use the snapshot and verify `hierarchyRecorded` in closed plans.
- Check live links via `okr-show KR --limit 20` (page `truncated=true` by incrementing `--offset` by returned rows) and cross-check `plan-summary PLAN --result KR --project PROJECT` or `plan-show` (project-to-KR links may exist without tasks).
- Search KRs via `okr-list --match "title" --direction ID --limit 5`. `measurement: null` means no recorded measurements; report `target` with unit and `path` + `targetLine` (or unset if `null`), linked task `title` and `tasks[].path`, and `measurement.source`.
- Read the [saved original](okr-progress.md#is-the-result-achieved) or note/project line via `read PATH N N`. The quote must concern the metric and contain number + unit; take the date from the minutes (including header) or owner. Save via `okr-measure KR --value 18 --date YYYY-MM-DD --source PATH --line N --quote "quote" [--display-note "context <= 60 chars"] --revision REV`, re-reading KR and source on conflict.
- Verify with `okr-show KR` (`measurement` shows the latest dated measurement; pass `--history --limit 5` for newest-first history). Report value, unit, date, and line link; flag `source.unavailable` without exposing unavailable quotes even from snapshots. For identical lines across trials verify line number and [evidence history](okr-progress.md#is-the-result-achieved).

## Initiatives and Wording

In the period board, the initiatives list under a KR supports **Add initiative**, **Link task**, and **Actions** for rewording.

- Add a new initiative via `okr-initiative-create KR "Title" --revision KR_REV --project PROJECT --request-id KEY` (project optional; reuse key on retry). Verify task ID, path, and link via `okr-plan PLAN --view tasks --result KR`. Set KR weight separately on owner decision (until weighted, the KR weighted percentage stays empty: [weights and exclusions](okr-progress.md)).
- To reword, take current `revision` from `okr-show ID` or `task-show ID` and run `okr-rename objective OBJ "New title" --revision REV`, `okr-rename key_result KR "New title" --revision REV [--sync-filename]`, or `okr-rename task TASK "New title" --revision REV --result KR`. `--sync-filename` on `draft` renames the `Plans/OKR/` file and updates links (on `active` without it, filename stays unchanged). History records prior wording and author ("AI" for CLI, "Owner" from board). Shared task renames appear in all active plans; closed plans keep snapshot wording.

## Move, Order, and Delete KRs

- **Move KR within a plan:** `okr-move KR --to-objective OBJ_2 --revision KR_REV [--allow-direction-change] [--plan PLAN] [--index N] [--preview|--token TOKEN]` works on `draft` and `active` (forbidden on `closed`). Preserves `taskIds`, `Tasks/*.md`, `contextProjects`, criteria, `metricBindings`, and `outcomeHistory`; updates objective, body link, `planOrder.resultOrder`, and weight (warning on preview if sum != 1). On `draft` skips `resultTransfers`/`decisions`; on `active` logs `linksHistory` without a false cross-plan transfer. Cross-direction moves require `--allow-direction-change`.
- **Objective and KR order (`planOrder`):** `okr-order PLAN --objectives O1,O2 --revision REV` or `okr-order PLAN --objective OBJ --results KR1,KR2 --revision REV` stores explicit order in `Settings/State/plans/<plan_id>.json`. Inside each objective, KRs group by `krKind` band (`monthly_metric` → `quarterly_metric` → `deadline`) and sort by `resultOrder` within each band regardless of `.md` filenames (forbidden on `closed`).
- **Delete / archive OKR:** `okr-delete ID --revision REV [--cascade-results | --reassign-to OBJ] [--archive] [--preview|--token TOKEN]` (or `record-delete`/`record-archive`). KRs can be deleted in `draft` or standalone, and in `active` only with zero measurements, `outcomeHistory`, transfers, reports, or snapshots (otherwise use `plan-scope --exclude` or `okr-criterion-resolve --resolution cancelled`). **Shared `Tasks/*.md` and `Projects/*.md` cards are never deleted or archived.** Empty objectives can be deleted in `draft`/`active`; non-empty objectives only in `draft` with `--cascade-results` or `--reassign-to`. Forbidden on `closed`.
