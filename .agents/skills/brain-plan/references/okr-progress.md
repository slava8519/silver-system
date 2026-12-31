# Criteria, Readiness, and Plan Tree

Verify the card's current `revision` before edits. Subcommands below use `second-brain --vault "$VAULT" --json`.

## Reconciling Links

1. For level-by-level recalculation or mapping tasks to criteria start with `okr-progress --details calculation --match "Plan Title" --limit 30` (optional `--as-of YYYY-MM-DD`, cutoff `min(as_of, today)` ignoring observations after `cutoff`). Exact title match is case-insensitive across active and closed plans; pass plan ID instead of `--match` when known, or check `plan-list --match "title"` on ambiguity.
2. Start the answer with `planId`, scope, and snapshot mode (`historical=true` uses `closedAt`; `hierarchyRecorded=false` means links are unknown; legacy `criteriaCount=null` means criteria composition is unknown — never backfill gaps from live cards).
3. Continue via `planId` and `--offset` from `nextOffset` with unchanged filters, verifying plan status per page and restarting on mode/total changes (counts cover the full selection before paging).
4. Omit `--details` for the objective-level summary, pass `--details work` for task links, or `--details criteria` for criteria (using plan ID; narrow with `--objective` or `--result`, which intersect in `plan-summary` and `okr-plan`).

In `calculation`, `total` counts rows across all levels and `pageSize` counts the current page; `summary` (`planTasks`, `unlinkedTasks`) covers the whole plan; `uniqueTasks` counts distinct task IDs under KRs (including missing cards), `links` counts KR-task pairs, and `criteria` counts criteria. One task ID may appear under multiple KRs; account for `unresolved` and `unavailableSources`.

| `rowType` | How to read |
|---|---|
| `objective` | Objective `objectiveId`; `progress` is its own calculation; share and contribution apply to the period total. |
| `result` | KR `resultId` under `objectiveId`: check `progress`, `weight`, `effectiveWeight`, `contribution` to objective, and `exclusion`. |
| `work` | Pair `(resultId, taskId)`: check `readiness`, weights, KR contribution, task/branch exclusion, `resolution`, and separate `completed` date. |
| `criterion` | Pair `(resultId, criterionId)`: report `baseline` (with line), operator, threshold (including `monthlyTargets`), `measurement` (and `displayNote`), and `resolution`. Distinguish measurement date, decision date, and `changedAt`; check `met` and `criteriaMet`. Objective-observed metrics (`owner="objective"`, `weight=0`) appear in `goal.metrics`, stay in their own KR calculation, and never overwrite `goal.progress`. |
| `unlinked` | Plan task with no KR (returned for the entire plan). |

In `--details work` / `criteria`, `links` and `total` count pairs of that kind (`resultReadiness` = KR result, `resultReadinessBasis` explains explicit kind basis, `workReadiness` = initiatives readiness). In `work`, `resultWeight`/`resultEffectiveWeight`/`resultContribution` repeat per KR link — count each once. In `criteria`, compare `effectiveProgress` (with resolution) and `factualProgress` (by measurement); flag `source.unavailable`; unweighted active criteria share equal weights.

`zeroWeights`, `missingWeights`, `missingValues`, and `excluded` count task links in `calculation`, pairs in `work`/`criteria`, and direct participants inside `progress`. Never substitute zero or baseline for a missing measurement. Verify quotes via `read-batch` with stdin `[{"path":"Notes/name.md","start":12,"end":12}]` at `source.path` and `source.line`, stating check boundaries on mismatch without re-walking the tree.

## Is the Result Achieved

Criterion resolutions take effect from the stated date (latest edit wins on the same day; earlier writes preserve later acceptance). Changing a manual or accepted resolution via `okr-criterion-resolve` requires explicit owner confirmation and `--owner-confirmed`.

### Period Measurements

A KR can have zero or more criteria. **Explicit prohibition:** never create formal boolean "Target: Yes" (`--kind boolean`) criteria on `deadline` KRs during planning. For `okr-criterion-add` and `okr-criterion-target`, choose `--period month` (calendar month), `quarter`, `test` (e.g., throughput >= target or latency <= target), `check` (yes/no), or `point` (point-in-time), distinguishing `--mode once` (hit in at least one closed month) vs `--mode every` (every month of the quarter). Keep each criterion's rule and unit separate; supply `--source PATH --line N --reason "why"`. Changing a manually set threshold, unit, period, or mode requires explicit owner agreement plus `--owner-confirmed` and reason; keep historical facts in their original unit.

For a ratio criterion use `--unit "%" --operator ">=" --target 60 --period month --mode once --ratio` and pass `--numerator N --denominator D` to `okr-criterion-measure` from one line covering completed and total runs of the same population in that month (never sum cumulative measurements).

Inspect `gantt-metrics PLAN --result KR --as-of DATE` (optional `--month YYYY-MM`; `--metric-month` for reports), checking `window`, `measurement`, `previous`, `met`, `confirmedMet`, and `confirmedWindow`. Never fill a current gap with the prior month (`interim` is provisional until period end). Distinguish missing measurement, zero, false, `noBase` (zero denominator), stale, unavailable, and incomparable data; a measurement period never sets a delivery deadline.

Compare latest `measurement`, date, `met`, and `resolution` (if only `baseline` exists, state baseline + date and the missing measurement), accounting separately for [acceptance and cancellation](cycles.md#acceptance-cancellation-and-cascade-close). The **Initiatives** column percentage reflects linked work readiness. [Checking KRs in browser](../../../../docs/guide.md#цели-и-ключевые-результаты)

1. Read `okr-show KR --criteria --limit 5` or `okr-criterion-show KR CRITERION` for baseline, operator, threshold (`monthlyTargets`), `proportional`, latest measurement, and source (cite quote for yes/no; name exact missing condition when incomplete).
2. Add criterion: `okr-criterion-add KR "condition" --kind numeric --operator "<=" --target 15 --unit "min" --weight 0.5 --short-label "label" --revision REV --request-id KEY` (`--primary` for main KR metric; `--proportional`/`--no-proportional` for linear scaling where `>=` requires `target > 0` or `target > baseline`, `<=` requires `baseline > target`, yielding `0` when `met=false` with unknown baseline/ratio; repeatable `--month-target YYYY-MM=VALUE` for `period=month`). `--kind boolean` without numeric fields is allowed only for substantive qualitative conditions (never formal "Target: Yes" on `deadline` KRs).
3. Record measurement after checking line & quote: `okr-criterion-measure KR CRITERION --value VAL --date YYYY-MM-DD --source PATH --line N --quote "quote" [--display-note "context <= 60 chars"] --revision REV` (`--display-note` also works with `--numerator`/`--denominator` and is editable on `source.unavailable`; pass `true`/`false` for boolean; add `--baseline` for baseline, or pass `--baseline VAL --baseline-date DATE --baseline-source PATH --baseline-line N --baseline-quote "quote"` at creation).
4. Update target: `okr-criterion-target KR CRITERION --operator ">=" --target 20 [--month-target YYYY-MM=VAL | --clear-month-targets] [--proportional|--no-proportional] [--short-label "..."] --revision REV` (preserves existing `monthlyTargets` unless `--month-target` or `--clear-month-targets` is passed; quote operators). Rename without losing ID/history: `okr-criterion-rename KR CRITERION --title "New Title" [--short-label "..."] --revision REV`. Delete clean criterion without history: `okr-criterion-delete KR CRITERION --revision REV [--preview|--token TOKEN]` (forbidden if history exists — use `okr-criterion-resolve --resolution cancelled`; deleting `primary=true` clears `metricBindings` and YAML `unit`/`target`). Weight: `okr-criterion-weight KR CRITERION --value 0.3 --revision REV` (or `--clear`). Inspect via `okr-criterion-show KR CRITERION [--history measurements|baselines|targets|resolutions]`.

For `okr-measure`, `okr-criterion-measure`, and baselines you may use a directly accessible line from `Sources/Originals/` or `Sources/Extracted/` (`path` from receipt, recording `id`/`ref` if known; `original ID --start N --limit 1` for archive text). Check date, value, and unit in context without duplicating into a note; re-read history, quote, and revision; report `unavailable` gaps; task readiness does not count as a measurement.

In immutable originals, identical lines under different trials have different line numbers — verify number and heading before writing (fixing a line number at current revision appends new evidence while keeping old; identical measurement + line is idempotent). In editable cards lines can shift; page `okr-criterion-show KR CRITERION --history measurements --limit 5 --offset 0`.

Record observations dated no later than today. For "22.11.2026: 7 of 10 control samples passed" (unit "samples"), record `7` on `2026-11-22` preserving both numbers and unit in the quote. For "Target coverage 95%. Actually measured 20%." or "Did not reach 95%. Actual readiness 20%.", the measurement is `20` ("coverage below 95%" is only an upper bound). If minutes retract 47.2% and confirm 18%, record `18`. Fix a wrong same-day measurement using fresh KR revision, correct value, and source line; isolate the exact date+result quote when multiple dates share a line.

## How Readiness Is Calculated

For an objective and KR with [resolved `krKind`](gantt.md#objective-or-kr-due-date) (`monthly_metric`, `quarterly_metric`, `deadline` via `effective_kr_kind()`), read `progress.value` and `progress.readinessBasis` in `calculation` mode (`cutoff = min(as_of, today)`):

- `delivery` (`deadline`): 100% on completion or on-time confirmation (`completed` / `confirmedOnTime`; late completion also yields 100%; moving a due date never closes). Otherwise weighted task readiness (`work`; 100% yields `awaitingAcceptance`).
- `quarterly_metric`: weighted score of active (non-`cancelled`) criteria at `cutoff`. `unavailable`/`missing`/`stale`/`incompatible`/`noBase` yields `None`; if any positive-weight criterion is `None`, `progress.value = None`, `status = "incomplete"`, `hasEstimates = False`, `readinessBasis = "metricPlanned"`.
- `monthly_metric` over quarter months `[M1, M2, M3]`:
  - `M > cutoff[:7]` → `future`, `monthScore = None`;
  - `M == cutoff[:7]` and `cutoff < end(M)` → `interim` (excluded from `closed` and `S(M)`);
  - closed month (`M < cutoff[:7]` or `cutoff >= end(M)`): includes criteria defined `<= end(M)` and not `cancelled` `<= end(M)` using `monthlyTargets.get(M, target)`. `accepted_by_stakeholder` with `res_date[:7] == M` scores `100` (if source available); `missing`/`stale`/`incompatible`/`noBase` → `0` (`met=false`); any positive-weight `unavailable` yields `S(M) = None` (`state="unavailable"`).
  - `closedMonths = {"met": N, "totalClosed": k, "totalQuarter": 3}`. If `k == 0` or any closed `S(M) is None`: `progress.value = None`, `status = "incomplete"`, `hasEstimates = False`, `readinessBasis = "monthlyMetricPlanned"`. For `k in {1, 2, 3}`: `Decimal` mean `sum(S(M)) / k` (`k < 3` → `status = "complete"`, `hasEstimates = True`, `readinessBasis = "monthlyMetricInterim"`; `k == 3` → `hasEstimates = False`, `readinessBasis = "metric"`).
- **No `workEstimate` fallback on metric KRs:** if `monthly_metric` or `quarterly_metric` metric result is `None`, `progress.value` stays `None` (`childValue` and `childHasEstimates` are kept separately for inspection only).
- **Objective-observed metrics (`owner="objective"`, `weight=0`):** stays in its KR calculation and projects into `goal.metrics` without overwriting `goal.progress` (legacy `outcomeHistory["objective/<id>"]` with `mode="metric"` is ignored in `goal.progress`). If any KR with `weight > 0` has `progress.value is None`, `goal.progress.value = None`.
- Priority completion/metric preserves the underlying calculation in `childValue`, `childHasEstimates`, `childFormula` — never sum it with the total or fudge task estimates to match.

- Batch-set weights (`Σ = 100%` / `1.0`, tolerance `1e-6`, atomic `op_log` entry): `okr-weights --scope objective|key_result --owner ID --weights-json '[{"id":"...","weight":"0.4"}]' [--allow-partial] [--revision REV] [--preview|--token TOKEN]` (`--allow-partial` permits `<= 1.0` in draft). Single weight: `okr-weight KR [--task TASK] --value 0.3 --revision KR_REV --preview` (or `--clear`), then `--token TOKEN` (standalone KRs have no preview). Explicit `0` excludes contribution; missing weight needs clarification.
- Inspect task history via `task-readiness TASK --limit 3`, recording estimates per [readiness rules](readiness-estimates.md) and completion by its own evidence. In `okr-plan PLAN --view gaps`, `unavailableReadinessTaskIds` flags tasks whose readiness citation needs verification (`check` shows log line and source path).
- Reconcile totals from [one calculation](#reconciling-links): period `progress.value` is the arithmetic mean of participating objectives (`weightSum` empty). Inside objectives/KRs, `items[].weight` is original share, `items[].effectiveWeight` is normalized share, `items[].contribution` is pp contribution. Initial/edited unexcluded weights sum to `1`; on exclusions, remaining weights divide by `progress.weightSum` when known and `0 < weightSum <= 1` (e.g., 50%/30%/20% with 20% carried over -> `weightSum = 0.8`, 100% and 60% -> 62.5% and 37.5%, total = 62.5 + 22.5 = 85%; excluded item keeps `weight` with `effectiveWeight = 0`).
- Verify `status`, `missingWeightCount`, `missingValueCount`, `hasEstimates` (`progress.value = null` means positive-weight participants need weights and readiness; explicit `0` contributes 0 even if readiness is unknown). Legacy snapshots with custom owner formulas show stored total and available shares.

## Carryover to Another Period

For [full removal or move](plans.md#composition-and-gantt) use `plan-remove`. Below keeps the row and toggles calculation scope (in active plans replace `--preview` with `--token TOKEN` after verifying impact):

1. Locate row in `okr-plan PLAN --view results --limit 5`, checking `items[].id`, `objectiveId`, `plan.revision`, and `okr-progress PLAN --details calculation`.
2. On owner decision, exclude via `plan-scope PLAN key_result KR --exclude "Carried over to next quarter" --revision PLAN_REV --preview` (also supports `task`, `objective`, `group` with `project/ID`, `direction/ID`, or `outside`), checking `rowId`, `reason`, and new `revision`.
3. Re-run `okr-progress --details calculation` checking `exclusion.reason`, own percentage, `weight`, `effectiveWeight`, `contribution`, objective/period totals, shared-task links, and `plan-tree PLAN --result KR --limit 5`.
4. To restore, take fresh `revision` and run `plan-scope PLAN key_result KR --restore --revision PLAN_REV --preview`, then re-check readiness after `--token`.

Participation history lives in plan state. If all children of a KR/objective are excluded, `progress.retained` keeps its own readiness from original weights while excluding that branch from its parent (excluding all objectives leaves period total empty). Including work in the next quarter requires a separate owner decision.

## How Rows Link

- `plan-tree PLAN --result KR --limit 10` (omit `--result` for full plan) returns `id`, `key`, `parentKey`, `level`; check milestone dates via `task-schedule ID`. One ID may appear in multiple branches; unique tasks come from `okr-plan PLAN --view tasks`.
- In OKR plans use [initiative composition](gantt.md#initiatives-and-metrics); in non-OKR plans verify both tasks are included and [change parent](plans.md#composition-and-gantt), verifying via `plan-tree`. Calendar links use [dependencies](dependencies.md).
- Link context project: `okr-context KR PROJECT --add --revision KR_REV` (or `--remove`), checking `okr-show KR --projects --limit 5`. Unlink task: `okr-unlink KR TASK --revision KR_REV --preview`, then reconcile KR and plan after `--token` (a task may remain via direct link or another KR).

When updating from spreadsheets, read headers, units, sheet name, and cell coordinates, match by stable IDs and period context, and save an excerpt note with date, filename, sheet, and cell address (distinguishing blank cells, estimates, and measured facts).
