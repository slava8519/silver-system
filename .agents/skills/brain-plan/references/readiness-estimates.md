# Estimating Task Readiness

Answer "how ready now?" with stored value, date, and evidence via `gantt-row ID`, "estimate" with a proposal, and "update percentages"/"update Gantt" by writing justified changes to task cards.

## Finding What Changed

Start with processed Inbox items, checking source quotes, event dates, task history, and recent manual decisions, plus current direction rules (including overrides of prior confirmation rules), and compare against the latest recorded estimate. One task across multiple plans has one ID and one history; matching titles alone never merge tasks.

When asked to check Inbox impact on OKRs, read `okr-progress PLAN` and all pages of `plan-readiness PLAN` before and after updating, comparing exact values by ID (count changed percentages and weighted contributions; for already-completed triage use a prior copy or history).

- Active plan: `plan-readiness PLAN --review-on YYYY-MM-DD --limit 20`, paging `--offset` via `nextOffset` to completion and reconciling unique IDs against `planTotal` (covers direct and KR-linked tasks; `null` = unknown, zero/fact/estimate/date/author shown separately). Verify lines via `read PATH N N` using `sourcePaths[source.pathIndex]` and `source.line` (or `original ID --start N --limit 1` for Inbox originals; `cardLine` = line in task). For closed plans omit `--review-on` and cite `snapshotPath` and `snapshotLine` (coordinates reflect closing time).
- Filter candidates with `--candidates` (`total` = selected, `planTotal` = whole plan). Inspect `reviewFlags`: `unknownValue`, `missingTask`, `unavailableSource`, `pastForecast` (incomplete with forecast before review date), `zeroAfterWeek` (0% 7+ calendar days after start), `laterCitedEvent` (newer cited event, including same-day with confirmed order), `laterDirectionEvent` (for an active standalone direction task `project: null`, a dated cited direction event newer than latest estimate/review — check `directionEventDate`, `directionEventPath`, `directionEventLine`, `directionEventText`), `firstGanttReview`, and `unreviewedGantt` (drift since review marker; does not imply author).
- Separately check new minutes, Inbox triage, and period project events, including tasks without `reviewFlags` tied to outcome, project, owner, or alias evidence (`project-gantt ID` shows project tasks; separate event date from Markdown edit time).
- Fetch details only for selected rows: `task-readiness ID --limit 3` (percentage history), `gantt-row ID` (manual decisions, events, quotes), `project-updates PROJECT --limit 3` (project log). Name conflicting sources and dates; check event occurrence for milestones; older events do not alter current readiness.

## Choosing a Percentage

1. Source `fact` requires a measured share of **this task's completion** (an estimate remains `estimate` even with an exact number). For countable equal units compute `100 × done / total` ensuring the denominator covers the full task (e.g., "3 of 4 samples accepted" = 75%). Pass rate, KR target, and elapsed time alone never determine task readiness.
2. For qualitative evidence use the direction's agreed scale if any, or compare completed vs remaining work using intermediate values as warranted and explaining the basis:

   | Estimate | Basis |
   | --- | --- |
   | 0% | Confirmed work has not started. |
   | 10% | Analysis started or first attempt made. |
   | 30% | First intermediate result achieved. |
   | 50% | Roughly half done, or owner confirmed progress and gave ETA for remainder. |
   | 70% | Core work done; specific checks and finishing steps remain. |
   | 90% | Deliverable ready for acceptance or in use; final sign-off or release remains. |

3. For 100%, check full-scope completion and open subtasks; if a source explicitly confirms full acceptance without a percentage or count, record 100% as `estimate` citing the acceptance quote. If no longer needed, state who decided when and follow owner closure conventions. Percentage, completion date, and KR achievement require separate evidence ([schedule and completion](schedule.md)).
4. Without new facts keep existing values and decisions — repeated messages, due date arrival, and lack of news change nothing. Never zero out confirmed progress. Revisit autonomously when new materials arrive.
5. If no start evidence exists, inspect full task history and preserve any existing estimate. For a previously empty row, ~0% is allowed only when explicitly permitted by direction rules (`allow_zero_without_data: true`) with dated evidence in the project card — then record `0` as `estimate` with quote and reason "no start evidence" (otherwise leave empty). Check explicit boolean `allow_zero_without_data` in live project direction rules (`inbox-rules`; never infer from `instructions` text or emails); policy-based writes store `ruleRevision` and mark reviewed sources for next time. Owner confirmation is not required.

## Record and Verify

When updating from a new confirmed outcome, autonomously update affected [briefs](gantt.md), readiness, and evidence-backed [forecasts](schedule.md) per each field's rules. Preserve event date, exact quote, and link; never overwrite manual wording without permission. Distinguish a new stage from retelling, forecast, or another task — semantic interpretation and percentage choice belong to the agent (core validates links, revisions, `workEventId`, `sources` multiset, chronology, and manual/fact guards without filtering prose). For corroboration use [`same_as`](../../brain-intake/references/queue.md#linked-cards-and-event-date); if a new event leaves percentage unchanged, writing with the new `workEventId`, date, or source still logs verified evidence (identical writes are idempotent). Never duplicate already-logged events; separate two independent events on one line via distinct `fact_key` and `workEventId`.

Collect outcomes by task ID across all plans, pick one summary estimate for the latest confirmed stage accounting for prior stages, keep independent stages as separate events, and never inflate progress from duplicate sources or extra targets.

**From the first Inbox-event estimate onward** and after manual estimates, act without extra chat or dashboard confirmation:

1. Link new facts via [Inbox triage](../../brain-intake/references/queue.md#linked-cards-and-event-date) and inspect `latest` dated events via `gantt-row TASK`. After a manual edit check `recordedAt` and earliest arrival time if known (materials predating the manual edit do not prove new progress; for legacy undated manual entries require a strictly later event date). Compare outcome dates across event-based estimates (tie-break same-day events by first appearance order in the log).
2. Read current `revision`, event date, `workEventId`, and its `sources` list (or any exact citation from `event.sources`, including via `corroborate`, when unambiguous; pass explicit `workEventId` if multiple events match). Core verifies the exact multiset of `sources` regardless of order while preserving card order, rejecting extra, missing, or duplicate citations. Call `task-readiness TASK --value PCT --kind estimate --actor ai --date DATE --source PATH --line N --quote "exact quote" --revision REV --reason "done and remaining"` (or pass `workEventId` and `sources` via parameters, including when linking `kind="fact"` or `actor="manual"` entries with their guards intact). Project, plan, and KR are optional; actor is AI (never pass `--owner-confirmed`); verify `workEventId` against the task event ID and prior history line.
3. The agent verifies transition direction and subject (e.g., return shipping or testing the next sample can be a new stage; rewording, overlapping excerpts of one result, or option lists do not prove new progress). Keep the prior value on ambiguity; on conflict re-read task and history without blind retries. For manual overrides without new work, the owner edits the value in Gantt.

Parsing phrasing (e.g., extracting completed vs remaining in "Checked three components, fourth tomorrow" and handling negations, retractions, promises, or no-news) is the agent's responsibility — core does not reject `estimate` on quote wording.

For initial readiness input a note or project line is also valid; keep a measured `fact` until the next measurement, then use confirmed new stages for `estimate` (refusing to overwrite a `fact` does not require asking the owner). Use `--kind fact` for explicit measured %, or `--kind fact --count 3 4 --value 75` for counts like "3 of 4" with both numbers in the quote; if multiple numbers share one quote, pass the selected number's character span `literal_span: [start, end]`. Round repeating decimals to hundredths; never round an unfinished positive share to 0% or 100%.

Verify quote and full line confirm the same date (check excerpt bounds and `literal_span` on mismatch, especially if starting mid-token/number); never echo quotes when `source.unavailable`, even from a closed plan.

If `task-readiness ID` returns `diagnostic.status="invalid_readiness"`, report `revision`, `statePath`, `invalidTotal`, and 1-based `invalidRows` (first 100) — an empty list does not mean no history; preserve the log untouched without deleting rows or zeroing readiness.

After writing, re-read `gantt-row ID` (checking percentage, kind, date, quote) and [weighted totals](okr-progress.md) across all affected active plans. In the browser KR form use **Fact** and **Attach source** (or **Ratio from source** for counts, keeping date and percentage/count from the same clause).

## What to Report to the Owner

Report changes and material risks (for updated estimates show old -> new %, `≈`, and evidence). Missing data, omitted dates, or out-of-period forecasts alone do not warrant a question; never ask the owner to collect statuses, find dates, or repeat decisions. Give full per-task lists only on request, without duplicates.

Ask only when sources have an unresolved material conflict or a management decision is required: show what was checked, propose options with consequences, and ask one consolidated question for linked tasks (or explicitly state no owner decisions are needed).
