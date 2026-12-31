# Gantt Row Briefs and Owner Edits

Use `second-brain --vault "$VAULT" --json` with the subcommands below. To open the UI for manual edits run `second-brain --vault "$VAULT" work --port 0 --open-browser` (never paste the one-time owner token URL into answers or cards).

Compare forecast vs baseline via `gantt-row ID`: `baseline` and `baselineLine` show the plan baseline date and line; `due` shows the agreed due date.

For a task bar's percentage check `readiness` (latest dated value, kind `fact` or `estimate`, and evidence; `null` = unknown, `"0"` = recorded zero) and `completed` for confirmed completion. In a closed period use that plan's Gantt and snapshot. [Estimate readiness from sources](readiness-estimates.md) · [Check weights and objective totals](okr-progress.md)

To edit percentage manually in Gantt, the owner clicks the value or dash on the task row. When instructed to record the owner's dated decision, run `task-readiness ID --value PCT --kind estimate --actor ai --owner-confirmed --date YYYY-MM-DD --reason "owner evidence" --revision REV`, then verify `task-readiness ID --limit 3` and `okr-progress PLAN --result KR`. On cross-quarter moves check [plan scope participation](okr-progress.md).

In the dashboard open **Projects & Gantt**, select a plan or project (in OKR Gantt the overview expands down to KRs; `/#plan/PLAN_ID?task=TASK_ID` expands the branch and task card; "History" corresponds to `latest`; forecast and dependencies toggle in **View**). Verify `gantt-row ID` or row history after writes.

## Initiatives and Metrics

In an open OKR plan a standalone initiative belongs to a KR. Add it via [okr-initiative-create](okr.md#initiatives-and-wording). For work inside an initiative create or select a task, [add it to the plan](plans.md#composition-and-gantt), verify membership, read `plan-tree PLAN`, and run `plan-parent PLAN TASK --parent INITIATIVE --revision PLAN_REV --preview` (`--clear` instead of `--parent` to unlink), then replace `--preview` with `--token TOKEN` and verify the tree by ID (never nest another initiative or deeper level).

For briefs read `gantt-row INITIATIVE --plan PLAN --work-events --limit 3`. Account for confirmed events, separate discrepancies from the initiative's own readiness, and preserve manual briefs and individual task dates.

`gantt-metrics PLAN --result KR [--as-of YYYY-MM-DD] [--month YYYY-MM]` shows [criteria and measurements](okr-progress.md#period-measurements) (`--objective OBJ` for all KRs of one objective). Compare facts of the same unit and period; new values appear under the KR and in the single report card — never create milestones, tasks, or formal boolean "Target: Yes" criteria on `deadline` KRs for them.

Bind or set a short label via `gantt-metric PLAN KR CRITERION --owner result --short-label "label" --clear --revision REV` only when no prior points exist. When prior bindings exist, keep `ownerKey` and all `points` via `--owner objective` or `--owner result` repeating `--point ID=THRESHOLD` or `--point ID=target` instead of `--clear`. With `--owner objective`, the metric always has `weight=0`, acts strictly as an observed indicator in `goal.metrics`, never overwrites `goal.progress`, and does not require `objective.outcome.mode == "metric"`. A `shortLabel` up to 80 chars does not alter title or threshold.

## Objective or KR Due Date

Read `gantt-outcomes PLAN --owner-key result/ID --full` (or `objective/ID`; omit `--owner-key` for paginated rows including unset ones; `--full` includes history). Preserve manual owner decisions (`actor=manual`).

For a KR you may pass `--start 2027-01-01` and `--due 2027-01-29` to `gantt-outcome` with evidence for both dates (e.g., "Planned start — 2027-01-01. Due — 2027-01-29."); omitted start is preserved (`--clear-start` with confirmation removes it). Re-read start and due after writing. Only KRs support `--start`; exact start+due draws a KR bar even without initiatives (leave readiness empty if unknown).

Select one of three KR kinds (`--mode`): `monthly_metric`, `quarterly_metric`, or `deadline` (`metric` is a legacy alias resolved via `effective_kr_kind()`). `gantt-outcome` replaces the decision wholesale — check and pass all retained fields, e.g., `gantt-outcome PLAN result/ID --revision PLAN_REV --mode deadline --due-quarter 2027-Q1 --source PATH --line N --quote "exact quote"` (repeat `--source`, `--line`, `--quote` in matching order when due date and completion cite different lines; actor stays `ai`).

- **Non-destructive kind switch:** when switching `deadline -> monthly_metric | quarterly_metric`, if the KR had a deadline (`due`/`dueMonth`/`dueQuarter`/`proposedMonth`), pass `--clear-deadline` and non-empty `--reason "..."`; linked tasks and history stay intact. `monthly_metric` and `quarterly_metric` forbid `--completed`, `--confirmed-on-time`, and (on new writes) `--due`, `--due-month`, `--proposed-month`; switching back to `deadline` preserves measurement history.
- **`--owner-confirmed --reason`:** when current `actor != "manual"`, explicit owner approval lets you pass `--owner-confirmed --reason "evidence"` without external `--source`/`--line` (no dummy notes needed). When `actor == "manual"` (or `proposalActor == "manual"` for `proposedMonth`), the entry is **protected from `actor=ai` overwrites even with `--owner-confirmed`** (`ConflictError`); likewise `ownerConfirmed=true` entries cannot be overwritten by `actor=ai` without `--owner-confirmed`.

For a `deadline` KR supply only the known precision (`--due YYYY-MM-DD`, `--due-month YYYY-MM`, or `--due-quarter YYYY-QN`; month never implies a day; pass `--reason` on changes, `--clear-deadline` to remove). Pass `--completed` or `--confirmed-on-time` for completion (never add formal boolean "Target: Yes"!). Verify history, `revision`, `ownerKey`, and citations; never attribute AI edits to the owner.

When planning a KR without a month, inspect forecast, task dates, dependencies, and history. Even when only a quarter is agreed, if evidence suffices you may propose a month within that quarter via `gantt-outcome PLAN result/ID --mode MODE --proposed-month YYYY-MM --reason "why this month" --source PATH --line N --revision PLAN_REV` (check `proposalActor` and `proposalSources`). "Pending confirmation" does not change active due date, overdue status, or weights. If data is insufficient keep "Due date needed" — never treat a measurement window, forecast, or single task due date as a commitment, and never create a proposal while reading a report.

Only for an adopted customer decision citing a reschedule, pass `--customer-decision` and evidence to `gantt-outcome` or both `task-due` calls, checking the `decisions` entry (never infer a customer decision from a date change alone; date changes preserve composition).

For a confirmed full-KR transfer, fetch revisions of both open plans and verify a target objective in the same direction, then run `gantt-transfer PLAN KR --target-plan NEW --target-objective OBJ --revision REV --target-revision NEW_REV --reason "evidence" --source PATH --line N --due-quarter YYYY-QN --preview` (passing only agreed precision). Check decision source, `taskIds`, `before`, `after`, `weightsBefore`, `weightsAfter`, `suggestedWeight`, and dependencies; if covered by instructions, replace `--preview` with `--token TOKEN`, re-check on conflict, verify both revisions, single ID, and both plans' compositions (plus tasks shared with other plans). Never duplicate the KR.

## Monthly Report

Read `gantt-report PLAN` (`--as-of DATE`, `--metric-month YYYY-MM`, optional `--objective OBJ` or `--result KR`, `--full` for evidence; page via `--offset` from `nextOffset`). Report v2.1 provides `period`, `status`, `start`, `end`, and groups KRs per objective into `layoutBand`: `monthly_metrics` (`monthSeries` with all 3 months and `closedMonths`), `quarterly_metrics` (`quarterMetrics` and `trend[]`), `month_grid` (project `deadline` KRs with `deliveryMonth`, zero boolean "Target: Yes"), and `unscheduled` (only `deadline` without due date; hidden if empty); objective-observed metrics appear in `objectives[].metrics`. Reading requires no text generation or writes.

The UI enables `draftShowMode` automatically for `status="draft"` and for `active` plans before quarter start (`today < startOfQuarter || asOf < startOfQuarter`, never on `closed`/`readOnly`/snapshots), toggled in `.gantt-head-actions`/`.okr-period-head` via `?draft=1` / `?draft=0` across tabs and Present mode. `draftShowMode` hides `%` readiness, `.gantt-fill` bars, unconfirmed readiness dates, Present-mode fact pills, and `.delivery-composition` on `draft`, while locking snapshot saving, inline readiness edits, and quick metric entry (KR weights and `Planned` status stay visible).

Before authoring fragments check primary lines; allow at most two short fragments per objective without overwriting `manual=true` or including unproven claims. Write via `gantt-report PLAN --as-of DATE --revision REPORT_REV --fragments -` with matching measurement window and no objective/KR filters, passing a stdin JSON array with `objectiveId` and `sources` (`[{"path":"Notes/name.md","line":12,"quote":"exact quote"}]`):

- `"field":"summary"` and `"text":"..."` — <= 200-char summary above the table (do not repeat the table).
- `"field":"escalation"` — only a confirmed unresolved blocker the team cannot clear alone that impacts a concrete active due date (`resultId`, `confirmed:true`, `unresolved:true`, `external:true`, `blocked` and `action` <= 105 chars each; core fills the due date; omit risks, hypotheses, missing measurements, and routine questions; send nothing externally).

After reschedules re-check impact on the new due date; if checked and no escalation remains, send `"field":"escalation","text":""` with verification evidence (never without checking). Check new revision and status (`current`, `empty`, `unchecked`, `stale`, or manual `hidden`); never blindly echo stale text.

Save a snapshot issue via `gantt-report PLAN --as-of DATE --revision REPORT_REV --save` (matching window, no filters), inspect `gantt-report PLAN --snapshot ID` without date, and inspect prior cells via `--legacy` without auto-copying them.

## Standalone KR Outside a Plan

Verify standalone status via `okr-show KR`; when `objectiveId` and `planId` are absent, read `gantt-row KR --kind key_result --limit 3` (`--changes` for history, `--work-events` for linked task events; clarify if an objective is named but missing). For `gantt-edit` JSON pass `"kind":"key_result"` and omit `planId`, following the same brief format and source verification.

## Formatting Briefs and Events

Use one format across plan Gantt, project Gantt, and standalone tasks/milestones:

- In `## Коротко` start with a current summary (<= 160 chars), followed by confirmed fields only in order **Сделано → Дальше → Мешает → Риск → Срок → Решение** (or EN equivalents matching card language; each field once <= 240 chars, total <= 700, separated by ` • `, colon after label, `; ` inside a field, e.g., `Stand ready for check. • Done: restored DB; verified access • Next: rerun suite`).
- If only a summary is known for a task, milestone, project, or direction, one sentence suffices; a plan, objective, KR, or group needs at least one confirmed detail (keep current brief if none exist; never guess).
- In `## События` / history log one change per entry using the same fields for multiple confirmed details of that event; pass event date separately without repeating it at the start, preserving exact quotes, authorship, and manual decisions.

## Gantt Row Briefs and History

Plan, objective, KR, and task group each have their own brief and history (deep links: `/#plan/PLAN?row=objective/OBJ`, `/#plan/PLAN?row=result/KR`).

In `--work-events`, count a shared `factId` row once, inspect all `effects` in scope preserving per-task differences and sources. One task ID may belong to two plans; for independent tasks [report consequences separately](../../brain-intake/references/queue.md#one-fact-and-multiple-projects) checking each task's history (even 100% on one task never proves project completion or KR achievement).

During Inbox triage verify every target in the receipt. For a cross-direction KR verify the source project in `contextProjects`, the live link in the KR, and both directions' rules; name the KR in [event targets](../../brain-intake/references/queue.md#linked-cards-and-event-date) and re-read `gantt-row KR --kind key_result --plan PLAN` (`latest`, `dateEvidence`, `sources`, `brief`). A task/milestone fact surfaces across all linked open plans via `--work-events`; write a separate group/plan/KR/objective event only for a confirmed change at that specific level. Late-arriving old facts append to history without overwriting fresher briefs or manual decisions (queue a proposal in Inbox instead); schedule, readiness, and completion changes require separate evidence.

1. For "update briefs and history of all objectives and KRs", find the plan via `plan-list` and read `okr-plan PLAN --view objectives --limit 5` and `okr-plan PLAN --view results --objective OBJ` (advance `--offset` by returned rows on `truncated=true`; for a single row, plan + row ID suffice).
2. Read `gantt-row ID --plan PLAN --kind KIND --limit 3` (`KIND` = `plan`, `objective`, `key_result`, or `group` with `outside`, `project/ID`, or `direction/ID`). For `personalization context` targeting `kind="gantt_group"`, pass `cardId` (present when `stored: true`), never `project/ID`, `direction/ID`, or `outside`. Use `--changes` for edits and `--work-events` for child task/card events.
3. Verify facts via `read "Notes/name.md" N N` (and `okr-show KR --criteria` + measurements for KR achievement; task percentage reflects only task progress). Summarize objective outcome across KRs, KR status by criteria, and period-level shifts; add date, risk, or decision only with level-specific evidence.
4. Apply the [brief and event format](#formatting-briefs-and-events) (summary + >= 1 confirmed field for `## Коротко`).
5. Run `gantt-edit` with stdin JSON, e.g., `{"kind":"key_result","planId":"PLAN","id":"KR","revision":"REV","field":"brief","text":"...","sources":[{"path":"Notes/name.md","line":12,"quote":"quote"}]}`. Log a separate new fact in a second write with fresh revision, `"field":"latest"`, and `"date":"YYYY-MM-DD"` (or explicit `"date":null` if undated; pass `entryId` when editing an existing event; respect matching manual entries and preserve authorship).
6. Re-read each edited row to verify quotes, date, author, and level (`manual=true` rules below), reporting updated rows and gaps; read closed periods via snapshot.

## Project and Its Plans

Use the [project card](../../brain-record/SKILL.md#brief-and-project-events) for the whole project's brief and history (shown above tasks in project Gantt), and `gantt-row ID` for one task.

- Find projects via `activity-list --view projects --match "name" --limit 3`. `project-gantt PROJECT` shows tasks/milestones across all periods (including undated/unplanned). Check quarter ties via `activity-list --view plans --project PROJECT --limit 5` (`projectLink` counts planned tasks, KR-linked tasks, and KRs using the project as context); initiative titles appear in `okr-plan PLAN --view tasks --result KR`, and `activity-list --view plans --match "KR title"` finds the plan.
- Create new project tasks via `task-create "title" --project PROJECT --request-id KEY` (add to plan/KR only on request; change project start/due in its [canonical card](../../brain-record/SKILL.md)). Include/exclude a whole project via `plan-project PLAN --include PROJECT --revision PLAN_REV` (or `--exclude`), verifying `activity-list --view plans --project PROJECT --plan PLAN` (`projectLink.explicitlyIncluded` records owner choice even with 0 tasks; excluding keeps existing tasks/KR context; `activity-list --view projects --plan PLAN` gives `planLink` evidence).
- Include a project and bind as KR context atomically via `plan-project PLAN --include PROJECT --revision PLAN_REV --kr-id KR --kr-revision KR_REV`, checking both `revision` and `krRevision` (re-read both on conflict; tasks are linked to the KR separately).
- Find a task via `task-list --project PROJECT --match "title" --limit 3`; for an explicitly included project run `plan-project PLAN --project PROJECT --task TASK --revision PLAN_REV` (otherwise use [plan-add](plans.md#composition-and-gantt)), verifying `plan-show PLAN --task TASK` and reading snapshots for closed periods.

## Summary and Feedback Queue

"Review manual Gantt edits" is a separate queue: run step 5 first, apply steps 1–4 for needed edits, then step 6. If [Inbox](../../brain-intake/references/queue.md#reconciling-two-cards) is also requested, process owner answers first and then check live Gantt state (`inbox-new` alone is insufficient for Gantt).

A task has one ID and one review token across all active plans; never duplicate shared events. Check `gantt-row PLAN --kind plan --plan PLAN --work-events`. Appearing in the queue does not prove manual authorship — check `task-history ID --field all --limit 1` and date evidence, read normal project/direction briefs via `project-updates`, and propagate only confirmed card-specific consequences from primary permitted quotes (`Tasks/` lines alone do not qualify as `project-update` sources; if evidence cannot be verified, preserve the manual entry and leave a question).

1. Locate via `task-list --match "title" --limit 3` and read `gantt-row ID --limit 10` for revision, dates, text, author, links, and recent Obsidian edits.
2. Follow the [brief and event format](#formatting-briefs-and-events), finding evidence via `search "phrase" --include-history --limit 3 --brief` and `read PATH N N` (including quarterly archives; event date must come from evidence).
3. Run `gantt-edit` with stdin JSON per [above](#gantt-row-briefs-and-history) (omit `kind` and `planId` for a task, passing task ID and current `revision`), taking fresh `revision` from each response and verifying via `gantt-row ID`.
4. Preserve owner wording when `manual=true`; if new evidence changes the conclusion, append a separate confirmed event and [leave a question in Inbox](../../brain-intake/references/queue.md#reconciling-two-cards) on conflict with another existing card. Pass `gantt-edit --accept-manual MANUAL_REV` only after explicit owner approval of that exact wording with verified version and sources; re-read on conflict without duplicating facts.
5. Fetch the queue via `gantt-feedback --plan PLAN --limit 10` (increment `--offset` by returned items on `truncated=true`; omit `--plan` for all plans):
   - `kind="plan-projects"` (`id` = plan ID): read `plan-project PLAN --history --pending --limit 5` paging via `--offset` (newest first; reconstruct chronological order and verify project and tasks by ID against live composition).
   - Manual KR deadline: check `gantt-outcomes PLAN --owner-key result/ID --full`; carryover/objective text: `gantt-report PLAN --full` (manual decision is already active — check consequences without re-writing).
   - Task: read `gantt-row ID --manual --limit 5` (or add `--kind KIND --plan PLAN` for summary rows), checking current dates, notes, and deletions (initial review sets baseline dates), schedule moves via `task-history ID --field due --limit 5` (even if reverted), and links via `task-dependency ID` + `--history`. On `wordingChange` (or legacy `wordingLine` in `path`) check phrasing edits (legacy untagged lines did not distinguish author; propagate to another card only on explicit entity confirmation, otherwise leave a question and keep unreviewed).
6. Mark reviewed with `gantt-reviewed ID TOKEN` and re-fetch page 1 of `gantt-feedback` (marking updates task revision — re-read before subsequent writes). Skip marking if asked only to show edits; report what was applied where with entry/evidence links.
