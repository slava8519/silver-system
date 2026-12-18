# Plan Gantt chart

[Русский](gantt.md) · English

Run `second-brain --vault "$VAULT" work --port 0` and select **Projects and Gantt → Plans → Plan Gantt** in the local dashboard. Select any row to inspect its source (with `obsidian://` links for Obsidian Desktop), switch to presentation mode, or edit its card directly. [Open a working vault](guide.en.md#open-a-working-vault)

In **Projects and Gantt**, the **Plans** filter shows plans and periods. **Open Gantt** applies this filter. Search the catalog by plan name, choose an area or create a plan. In the chart, select **About the plan** beside its name to switch plans, inspect participating projects and links, refresh the data or close the cycle. The equivalent project action is **About the project**.

**Off-plan projects** (`#offplan-gantt`) shows a shared chart without requiring a plan. Include standalone tasks if needed. Open **Suggestions** (`#offplan-gantt?tab=suggestions`) to review potential projects or links to a key result. [Project activity](guide.en.md#project-activity)

Both chart and table nest an independent KR under its project when it has exactly one project and that project is visible. Other KRs appear as separate rows. A task shared by several KRs in the same project appears once under the project. Select a KR and expand its work list to see all its tasks. The standalone tasks toggle only affects tasks.

## Reading a plan through the CLI

Set `VAULT` to your vault path, then prefix the subcommands below with `second-brain --vault "$VAULT" --json`. For example, `second-brain --vault "$VAULT" --json plan-summary ID` counts tasks across all pages. Omit the ID for a single active plan. To find the largest active plan use `plan-list --status active --include-counts --limit 1`. The list counts distinct task references including missing ones. The summary checks the current cards or the frozen snapshot of a closed plan. For older snapshots without recorded OKR links (`hierarchyRecorded=false`), the overall summary remains available. Filters by objective or key result are rejected.

`uniqueTasks` counts distinct IDs. `completed` counts tasks with a confirmed completion date. `withoutCompleted` includes tasks at 100% readiness without confirmation (`readyWithoutCompleted`). Tasks excluded from calculations remain in the plan and contribute to `excluded`. Check `taskStatuses` for explicit labels, `withoutStatus` for unlabeled tasks and `taskStatusesOmitted` for labels omitted from the breakdown. If `complete=false`, inspect missing links, duplicates and invalid dates. The revision identifies the plan card. Refresh the summary after editing a task. With project or area filters, `unresolvedMembership` counts missing cards whose membership could not be established.

Run `plan-show ID --limit 20` for the plan membership and revision. Both `plan-show` and `plan-summary` support `--direction`, `--project`, `--objective` and `--result`. Combine them to narrow the results before paging. For a task supporting a key result in another area, specify the key result ID and the task’s own area. Rows excluded from progress calculations retain their decision markers.

In `plan-show`, `total` counts tasks in the entire selection and `planItemsTotal` counts all tasks in the plan. Add `--task TASK_ID` for one row. When `truncated=true`, increase `--offset` by the number of returned rows and keep the same filters.

Run `okr-plan ID --view objectives` for the objectives and `okr-plan ID --view results --objective OBJECTIVE_ID` for the key results of an objective. To inspect weights and contributions, run `okr-progress ID --details calculation`.

Use `project-gantt ID --limit 20` for the project dates, work items, readiness and predecessor counts. Use `task-dependency TASK_ID` to inspect the links.

Use `offplan-gantt` for projects outside active plans. Add `--include-standalone` for standalone tasks. Run `unpackaged-activity` for work outside current KRs and `work-suggestions` for potential projects and additions to existing KRs. Use `okr-show KR_ID --projects` to check linked projects.

### Task cards and initiative work

Read the shared task card with `gantt-row TASK_ID`. For events on work nested under a KR initiative in an active plan, use `gantt-row INITIATIVE_ID --plan PLAN_ID --work-events`. Read the plan’s membership with `plan-show PLAN_ID`.

For a task, `gantt-row` accepts `--plan` only with `--work-events`. Use `task-history` for dates. The `--changes` flag covers text edits on plans, groups, objectives and KRs. If access is denied, stop and check the permissions.

### Planned start and finish

Open **Edit dates** on the task panel. The `start` field holds the planned start. The `baseline` field holds the original planned finish. A revised start can fall after that baseline. It must fall on or before the agreed deadline `due`. Milestones have no start date. The forecast `forecast` and confirmed completion `completed` change independently.

For example, the owner confirmed that the work starts after pickup. Substitute the task ID to preview a move from December 28 to January 21.

```sh
second-brain --vault "$VAULT" task-schedule TASK_ID --start 2027-01-21 \
  --owner-confirmed --reason "After pickup"
```

Check `before`, `after`, active plans, predecessors and successors. A link has `conflict=true` when the predecessor's completion or forecast falls after the successor's start. Missing dates produce `null`. To save, repeat the same request with `--apply REV`, replacing REV with the preview’s `revision`. A single date edit leaves other dates and links intact. Use a forecast scenario to recalculate dates for dependent work.

The CLI records `ai` as the author. For a new date you can supply `--source PATH --line N --quote "exact quote"` with a line that identifies the planned start or finish and gives its full date. A report date or forecast alone cannot establish the plan. Replacing a manual or confirmed decision, restoring a manually cleared value or clearing a date requires explicit owner consent and `--reason`. Verify the result with `task-history TASK_ID --field start` or `--field baseline`. These entries stay in the Gantt journal. The `--field all` query groups the three separate histories for deadline, forecast and completion.

### Changing dates and checking their history

Use `task-history ID --field due` for agreed deadlines. Select `forecast` or `completed` for forecast or confirmed completion changes. The `total` count applies to the selected field. Machine events carry a state path, domain and revision. Markdown events include a source line.

`task-create "title" --request-id KEY` saves the task immediately. To preview a deadline change, run `task-due ID --date 2027-01-15`. To save, repeat the command with `--apply REV`, replacing REV with the returned `revision`.

For a known task and an explicit new date, the preview shows the old due date in `before`. Read the current dates first for a relative change such as “one week later”. For a forecast, use `task-schedule ID --forecast DATE` with verified evidence or a reason. Check `change.revision` and the new value in the receipt. For warnings or a request to check impact across plans, use `plan-show PLAN --task ID` for each affected plan.

## Project Gantt at any time scale

**Projects and Gantt → Project Gantt** shows all work with the project’s ID. The year-long workshop example has four items from February to December, with two selected for a quarterly KR. Changing a task’s forecast updates both active views. Closed plans have their own snapshots. [Example project](guide.en.md#project-activity)

**Plan projects** shows explicit project membership, selected work counts and projects linked as KR context. You can include a project with no tasks yet. Select an existing task to add it by ID. Removing explicit project membership keeps the work in the plan and preserves separate KR links. Ask Codex to review the plan’s manual edits to reconcile changes made in the browser. [Skill commands](../.agents/skills/brain-plan/references/gantt.md#сводка-и-правки)

**+ Work** adds a task or milestone to a project. Agree the project’s own start and due date on its card. **Entire project** fits those dates and the actual span of work, including forecasts beyond the deadline. **Year** shows January to December. The arrows move between years.

## Selecting a row

Before selecting a row, expand **Plan overview** under the chart to see the next agreed date and work with no dates. Select a work item’s title or bar for details. The panel stays in place while you scroll the table. On a wide screen, use **View** to dock it on the right or at the bottom.

Objectives, KRs and initiatives show the same three tabs under the title and progress indicator. **Work item** opens first. Select **Summary** or **History** to read the journal. For other rows, the bottom panel shows three columns on wide screens and section buttons on narrow screens.

Focus a row title and press **Enter** or **Space** to move to its detail heading. **Esc** in the panel returns focus to the row. Use **↑** and **↓** on row titles to inspect adjacent rows.

Project, plan and off-plan Gantts use the same formatting for summaries and history. For example, `Ready to test. • Done: restored the database; checked access • Next: rerun the test` shows the outcome followed by two completed items and a next step. Labels with a dash such as “Next — …” work too. The editor opens the original wording.

Each history entry shows its recorded date, author and evidence. When the body starts with the same date as the header, the panel shows it once. Expand a reference to read the quotation and source line. **Edit**, **Add**, **Correct** and **Edit dates** open a full-workspace dialog identifying the selected item. Formatting appears as you type in summaries and events. Place the cursor in formatted text to edit its Markdown syntax. Saving or cancelling returns to the selected row. In the underlying Markdown, task events are stored under the heading `Последнее`.

### Summaries and history for an objective or KR

In both chart and table, objectives have purple labels and nested KRs have blue labels. The label includes the number if the title supplies one. Select the **name of the objective or KR** without expanding its branch. The adjacent arrow toggles child work.

On the **Work item** tab, expand **Included work items** to open a task. For a KR, you can also open **Criteria and measurements** here. Expand **Dates, links and editing** to check how progress was calculated, review dates or open the card in Obsidian.

**Summary** shows the selected row’s own summary. **History** lists its entries with dates, authors and sources. Expand **Events from nested work items** separately to open a related task.

Plans and plan-specific groups can also have their own summaries and events. Ask Codex to **update the quarter’s objective and KR summaries and histories from the meeting record**. The assistant checks each row’s sources and saves confirmed changes on that row’s card. The result, completed work, next steps, blockers, risks, dates and decisions can be read separately. Edit a summary, add an event or correct an entry in the panel. Closed plans preserve the journals as they stood at closure. [How Codex maintains a row’s journal](../.agents/skills/brain-plan/references/gantt.md#сводки-и-истории-строк-плана)

### Choose what to display

An active OKR plan named “OKR Q4 2026” or “IV квартал 2026” opens on October, November and December of that year. Choose **Entire plan** to see dates outside the quarter. In narrow windows, **•••** opens the scale, filters, add menu and settings. Open the plan card under **About the plan**.

Choosing **Quarter** shows the current calendar quarter. For example, on 15 December the timeline runs from 1 October through 31 December. The arrows move by whole quarters. Select **Today** or press **T** to return to the current quarter. Closed plans use the snapshot or closing date as their reference.

Initially the scale shows progress bars, agreed dates and **Today**. A task or milestone with only a due date has a diamond. Under **View**, toggle due dates, start, baseline, forecast, completion, labels, dependency lines for the selection and the legend. A project Gantt can show the project’s own boundaries. On a closed plan the marker is the snapshot date. The browser remembers these preferences for this dashboard address. Open a row to see every recorded date for the selected item.

| Interface choice | How it helps |
|---|---|
| The task list and timeline share rows. Selecting either side opens the same card. Group by area, by project, or use a flat list. | A weekly plan can show project work, a trip and fragrance trials together. A single-project plan can use a flat list. Microsoft Project also pairs a task list with a timeline. [Microsoft Project](https://support.microsoft.com/en-us/project/work-with-the-gantt-chart-view) |
| Fit the whole plan, choose a shorter window or jump to **Today**. | Review the full horizon in a meeting and zoom in on a specific date when rescheduling. Trello also offers a shortcut to today. [Trello Timeline](https://support.atlassian.com/trello/docs/timeline-view/) |
| A bar runs from the start to the agreed due date. Without a due date its end uses the first available value in this order: completion, forecast, baseline. Individual date markers follow the **View** settings and include text explanations. | This distinguishes a span of work from a promised date. Text labels explain the marks independently of color. [W3C guidance on color](https://www.w3.org/WAI/WCAG22/Understanding/use-of-color.html) |
| Propose a due date on the timeline or enter an exact date in a form. The preview lists the old date, new date and affected plans before confirmation. | The form is keyboard accessible and avoids precise dragging. The preview identifies every plan that shares the task. [W3C guidance on dragging](https://www.w3.org/WAI/WCAG22/Understanding/dragging-movements.html) |

## One task in several reports

Include the same task ID in both plans for two reporting formats. Its progress history stays shared. When [one event affects several projects](guide.en.md#one-event-across-projects), the combined Gantt work history shows it once with links to each affected task. Each plan shows only its own tasks. Estimates are independent across tasks. Full readiness on one task does not close its project or key result.

## Progress on the timeline

The progress column shows the most recently recorded percentage to two decimal places. For example, 6 of 7 displays as 85.71%. Values near the ends remain distinguishable from exactly 0% or 100%. The bar and weighted KR, objective and plan calculations use the original precision. An estimate carries ≈. A recorded zero appears as 0%. An editable item with unknown progress offers a button to set it. A snapshot shows a dash. Confirmed completion has its own date. Open the work item for the date and source of its progress.

Select the percentage or set-progress action in the **Progress** column, or use the control beside the percentage in the lower panel. Enter 0–100, choose **Estimate** or **Confirmed fact**, verify the date and save. An older observation enters the history on its own date. You can separately record the completion date even after setting 100%. Other active plans sharing the task show the same progress.

Ask Codex to **estimate progress from the last meeting and show the evidence** for a proposal, or **update the quarterly Gantt percentages from the new material** to record supported changes with source lines. For countable work the assistant checks completed units. For other tasks it checks the evidenced stage and remaining work. Inbox review also updates estimates when new work is reported.

For example, you entered 30% for a fragrance comparison. A chat message confirms the first round, with a 24-hour check still to come. The assistant records the event on the task and its project and can set ≈60% with a citation and a reason. The manual 30% stays in history. This also works for a task without a project or plan. After you correct the percentage, a repeated message, a restatement or a plan cannot justify another estimate. Same-day updates require a verifiable order of entries. If the material arrived before your edit, a later date in its text cannot establish new work. Older readings without a recording time require a later event date. Even ≈100% leaves completion dates and project closure separate. [How progress is estimated](../.agents/skills/brain-plan/references/readiness-estimates.md)

If access to the original changes, progress readings, acceptance decisions and measurements hide its quotation even in closed plans. The history retains the date, author and recorded percentage.

When several messages concern the same task ID, the assistant reviews their results together and records the latest justified estimate. The journal orders same-day results. A second source can corroborate an event without changing progress again. A recorded measurement stands until the next measurement. Silence never resets progress. Estimating ≈0% on an empty row without evidence of a start requires explicit permission in the area rules and a dated line on the task’s own project.

For a quarterly review, `plan-readiness ID --review-on YYYY-MM-DD --limit 20` pages through recorded progress across the plan. Add `--candidates` for selected review items. Each gives a reason, such as missing progress, an elapsed forecast or a card event later than the estimate. Review new meeting notes and transcripts separately. [Select work and read its evidence](../.agents/skills/brain-plan/references/readiness-estimates.md#найти-что-изменилось)

With **View → Status labels and symbols** enabled, a check mark identifies confirmed completion. ↗ means the forecast is later than the due date or baseline. An exclamation mark appears when the agreed date or forecast has passed without recorded completion. Closed plans compare against their snapshot date.

Objective, KR and period percentages come from the OKR calculation. An aggregate stays blank if required data is incomplete. A closed plan displays values from its snapshot.

## Full Gantt chart for an OKR plan

A quarterly OKR plan opens as a **Plan tree** at the objective and KR level. Expand a KR to see its work, use **Expand work** to open every branch, or follow a task link to open its branch. A group bar spans its work’s known dates. **Collapse to KRs** restores the compact view. A task linked to several KRs has one bar and a link from its other branch. Filtering to one KR shows the bars within that branch. Plans without OKRs retain the existing hierarchy editor.

From **Objectives and key results**, open the period plan and select **Full plan Gantt**. It includes all tasks added directly to the plan or linked to at least one of its KRs, across projects and areas. A task supporting two results has one editable schedule. Filter by objective, KR or work without a KR link. The link above the chart returns to this period’s objectives.

In the sample **OKR на IV квартал**, database recovery, collecting the travel kit and comparing fragrance samples are linked work. Choosing a case is included separately and is the only item under work without a KR link. Each result board shows its target, latest measurement and quotation. Change the forecast on the task card and enter an outcome measurement separately. [Practice scenario](guide.en.md#objectives-and-key-results)

### Initiatives and metrics

In an active OKR plan the chart and table stop at initiatives. Choose **+ Add → Initiative** and select a KR. Select the count under its title to see the list and confirmed completion dates. Expand a row to inspect the work item. From this tab you can create work with its own deadline, attach a task or remove a link. The task, its history and plan membership stay intact. The list belongs to this plan. Older chains appear as a flat list. The brief includes recent events and readiness discrepancies without overwriting the owner's summary, weights or progress.

A **Metric** has its own line below a KR or objective. It stays visible when you collapse initiatives. Select a metric to set a **Short label on the Gantt chart** for this plan. Its card and the report keep the full name. Select it to inspect evidence, place it on the objective or attach calendar milestones as checkpoints. For ten trials, attach thresholds of 3, 7 and 10. Leave the last threshold blank to follow the KR target. The chart shows one metric with three markers. Dates and dependencies stay on the original cards. A standalone milestone keeps its own row. A date or work progress alone cannot establish a measured value.

### Result type and deadline

For a KR, enter **Planned start** and an exact **Agreed due date**. The progress bar spans both dates in the KR row even when there are no initiatives. Select the date at the end of the bar to edit the schedule. An empty bar with a dash means readiness is unknown. A recorded zero displays as 0%. The fill follows KR readiness independently of elapsed time.

A deadline on its own gets a date marker. A quarter-only commitment keeps its quarter label. Without both exact dates, KRs with initiatives retain the range of known work dates. Changing the planned start records a decision in this plan’s history and leaves task dates unchanged.

On the Gantt chart, select an objective or KR title and choose **Result type and deadline**. In the **Report**, select **Edit**, expand the objective and use the same action on the relevant row. The choice applies to this plan. Work weights and progress stay the same.

- **Metric** shows the measurement, its date and the target. You can also set an agreed deadline. To display a measure on an objective, set its type to **Metric**, open the KR metric on the chart and select **On the objective row**.
- **Delivery by deadline** shows an agreed day or quarter and confirmed completion. Leave the date blank while the deadline is under discussion. If you only know that delivery was on time, select **On-time completion confirmed without exact dates** and record the reason. Measurement history remains on the KR card.

Give a reason when changing an agreed objective or KR deadline. Both views show the change, for example **Q4 2026 → Q1 2027**. Choosing an exact day within the agreed quarter preserves the original change. The full report for the previous quarter lists a rescheduled objective excluded from that quarter once under **Agreed schedule changes**. Plan membership is managed separately.

For a task or initiative, choose **Edit dates → Agreed due date**, enter the new day, preview the change and confirm it. For a typo, select **Correct a date entry error without rescheduling**. Forecasts are separate. Ongoing work shows its status and due date. The report shows a change in the original due month. Work continuing beyond its due date can appear under **In progress** in the current month. Handwritten cell text stays intact.

### Objective and KR progress

Gantt and Report show the same percentage. The row details show the calculation basis and the underlying initiative or KR progress separately. Updating an objective leaves the status of its tasks unchanged.

- With **Delivery by deadline**, confirmed completion gives 100%, including late delivery. Timeliness is shown separately. Until confirmation, the weighted progress of the child rows applies. At 100% it is labelled **Awaiting acceptance**.
- With **Metric**, active measures on the row use their normalized weights or equal shares when none are specified. Reaching a target or confirmed acceptance earns 100% for that measure. Two equally weighted scores of 100% and 90% give 95%. If any positive-weight measure lacks a usable score, the chart shows an estimate from the work or KRs marked ≈. If this also cannot be calculated, no percentage is shown.
- An objective’s own result takes precedence over the weighted KR total. A metric placed on an objective contributes at that level. Otherwise each participating KR contributes its final score with its assigned weight. The plan total is the mean across participating objectives.

Rows without an explicit type retain their existing calculation based on work or KRs. Previously closed plans and saved snapshots keep their original values.

### Monthly report

In **All objectives and KRs**, the report opens with all objectives collapsed. Each heading shows the Gantt percentage when available. The ≈ symbol marks an estimate. Select a heading to show its metrics, KRs and months. This also works in presentation mode. Use **Expand objectives** or **Collapse objectives** to change all headings at once. A single objective or KR always opens in full. Returning to the full view restores your choices while the report stays open. Printing includes all details within the selected filter.

The Gantt chart shows current progress for an open plan and progress at closure for a closed plan. If this date differs from the report date, both appear in the header. New snapshots capture progress with the report. Earlier snapshots retain their original data.

Open **Report** beside **Gantt** and **Table**. The report date selects a calendar quarter. Past months show **Done**, the current month shows **Done** and **Plan**, and future months show **Plan**. Metrics include their observation dates. The draft uses confirmed completions, explicit outcomes, upcoming due dates, forecasts and checkpoints. Missing facts leave blank space. A past date filters available data. Save a snapshot to preserve a particular edition.

Choose **Edit** and select a month to inspect sources or revise a cell. Clear the text to hide a part or restore automatic text. AI updates preserve manual edits. The filter narrows the display to an objective or KR. **Save snapshot** captures the entire quarterly report in `Reports/Gantt/` with its own read-only link. Presentation and printing hide editing controls and working evidence. Press Esc to return.

If the vault check reports `gantt.source_unavailable`, inspect the decision history or the sources for the cell. Until the source line can be verified, the chart and draft omit the affected AI-supplied dates, delivery confirmation and cell text. Delivery progress falls back to work or KRs. Manual decisions and saved snapshots stay intact. Restore the original line or supply updated evidence.

### Defer a row to the next quarter

Record the new agreed deadline in [result settings](#result-type-and-deadline) or the task dates. Decide separately whether the row still counts towards the previous plan. If an open plan is named for a future quarter, such as **OKR Q1 2027**, switching from the chart to the report selects that quarter’s first day. The header shows the date of the progress calculation separately.

Open a task in the active plan’s Gantt chart or OKR board. Choose the action that matches where the row should remain.

| Goal | Action |
| --- | --- |
| Keep the same task in both periods | Choose **Link an existing task to this plan** in the next period. Both plans share a single card. |
| Keep a crossed-out row | Choose **Exclude from calculation** and enter a reason. **Include in calculation** reverses this decision. These controls also apply to objectives, KRs and groups. |
| Remove one link | In **Move, remove or change KR links**, unlink the task from one KR. Any direct membership or other KR link keeps the task in this plan. |
| Remove the row entirely | Choose **Remove from plan**. The direct link, all this plan’s KR links, milestone binding and task exclusion are cleared. Children remain in the plan without this parent. |
| Move the row | Choose **Move to another plan** and select an active destination. An existing row keeps its links. Otherwise the destination receives one direct reference. Choose a KR separately if needed. |

Select **Preview changes**. Review predecessors, successors, effective weights and progress before saving. Plan membership changes preserve card dates, dependencies and history. Refresh both plans after a conflict. Closed periods retain their snapshots.

For example, three tasks with weights of 50%, 25% and 25% are 100%, 49% and 0% ready. The first two contribute 62.25 percentage points. Excluding the third gives 62.25 / 0.75 = 83% readiness. Removing that task preserves the 83% result and the relative shares. Link history accounts for normalization. Check for a complete allocation when manually changing task weights again.

To move a task, get both revisions with `plan-summary ID`. Replace Q4 and Q1 with the source and destination plan IDs, TASK with the task ID, and REV_Q4 and REV_Q1 with the corresponding revisions.

```sh
second-brain --vault "$VAULT" plan-remove Q4 TASK --revision REV_Q4 \
  --target-plan Q1 --target-revision REV_Q1 --preview
```

The first call previews the impact. To apply, replace `--preview` with `--token TOKEN` using the returned token and keep the other arguments. Omit both `--target-plan` and `--target-revision` for removal only. Check `revision`, `targetRevision`, membership and [OKR progress](../.agents/skills/brain-plan/references/okr-progress.md). For `plan-add`, `plan-scope`, `plan-parent` and active-plan `okr-link`, `okr-unlink` and `okr-weight`, use `--revision REV --preview` followed by `--revision REV --token TOKEN`. These commands apply changes immediately if you omit both `--preview` and `--token`.

## How an edit reaches Codex

1. `Plans/` stores ordered task references. An ID resolves the task in `Tasks/` even after a file rename. Its YAML stores `start`, `due`, `forecast` and `completed`. The visible Markdown sections `Коротко` and `Последнее` hold its summary and events. The task owns its history and supporting references.
2. The editor remembers the revision it read. If the owner changes the Markdown, saving a stale revision reports a conflict. Rescheduling a due date also checks membership of the affected plans. Both interfaces use the same write operation.
3. Manual changes are immediately readable by Codex. Ask it to **review manual Gantt edits** to find date changes, manual progress values and edited summaries or events. Renaming work on the OKR board also enters the review queue. The card’s wording history records old and new titles and the actor. For CLI edits the actor is recorded as AI. Finishing the review stores a fingerprint of the reviewed version. A subsequent edit queues it again. The first review also checks previously recorded dates.
4. Ask Codex to **update the summary and latest events from the meeting**. It reads the selected task and the supporting note or project lines. Each AI entry needs a source. The assistant respects manual edits and asks before replacing protected text. Form edits reach the Markdown immediately. Skill-based processing starts when requested in the chat. [Planning skill](../.agents/skills/brain-plan/references/gantt.md)

## Three dates for one work item

Store `baseline` as `YYYY-MM-DD` to compare with the original schedule. Gantt shows the baseline and the number of calendar days between it and the forecast. Replanning can move the start after the baseline. The agreed due date is stored independently in `due`.

| Marker | Meaning | How to change it |
|---|---|---|
| ◆ Agreed due date | The agreed date for delivery, stored in the existing `due` field. | Reschedule it when the agreement changes. |
| ▲ Forecast | The current estimate, which can fall before or after the agreed date. | Enable **View → Forecast** and drag the triangle or use **Edit dates → Forecast**. Review the new estimate and affected plans before saving. |
| ✓ Confirmed completion | The actual completion date, empty until confirmed. | Select completion and supply evidence. In Codex, cite a supporting line or the owner’s direct confirmation of the result and date. |

Suppose an April 15 Inbox original forecasts delivery on April 25 and keeps the agreed April 20 deadline. The assistant can cite it for the April 25 forecast. An independent calculation carries its own explanation. Finishing one stage leaves the completion date for the entire task open.

If you set or clear a forecast yourself, a new date in meeting notes cannot override your decision. The same protection applies to decisions you confirmed through the assistant and to Markdown values that differ from the recorded history. Check the latest entry with `task-history ID --field forecast --limit 1`. To change or clear a protected forecast through the assistant, state the specific decision. The assistant then includes `--owner-confirmed --reason "owner decision"` in both the preview and the write. History records `ai` as the author and `ownerConfirmed=true`. You can still edit the date yourself in Gantt.

A personal task can have only a forecast. Every date is independent. The date-evidence section below a task’s dates shows corresponding Markdown lines and the history of forecasts and completion recorded through the chart or skill. Confirming completion retains the last forecast and current due date. Changing the agreement requires a separate rescheduling action. [Schedule commands](../.agents/skills/brain-plan/references/schedule.md)

## Practice walkthrough

In the example dashboard open **Запуск Маяка** and the row **Проверить восстановление базы**. Expand a source under History. Edit and save the summary. Select the same task in **План недели** and compare the text. Then propose moving its due date and check which active plans the preview lists. [Practice plans](http://127.0.0.1:8768/#activity?view=plans)

Open the chart for `local/GanttLab` in your browser. You can also open the same folder in Obsidian to check the records. You can repeat the sequence for the travel kit and the cedar trials. For a fresh practice vault run these from the program folder.

```sh
python3 examples/gantt_vault.py local/GanttPractice
python3 -m second_brain --vault local/GanttPractice work --port 8768
```

In the fresh example ask Codex to **move the database recovery test forecast using the latest Окно проверки на стенде note, and verify the deadline in the launch and weekly plans**. Its original forecast is 24 November, the revised forecast is 27 November and the agreed due date is 25 November. The example also covers issuing the travel kit and comparing cedar trials. For **Подготовить резервную копию**, the dated record **Акт резервного копирования** provides evidence. All of these records are fictional.

## Milestones and dependencies

A milestone is an event with zero duration. In **Запуск Маяка**, **Готовность к переключению** is a milestone with its own card and agreed date. On that card specify which tasks must finish first. The same dependency applies in other plans using those work items.

Run `task-dependency B` and check both predecessors and successors. If B depends on A, use `task-dependency B --add A --revision REV_B`. Replace `--add` with `--remove` to drop the link. Pass the revision you read for B in both cases. Links apply across active plans and leave current dates intact.

Select a predecessor and choose **What if…**. Enter a proposed finish date. For each affected row, the calculation shows the previous and proposed forecast, the plans that include it, and any calendar days of slack or delay against a known due date. A milestone with several predecessors can occur on the latest predecessor’s finish date. Its own later estimate is retained. A missing finish date or task duration is explained in the preview.

Close the preview to try another date. Confirm it to save the calculated forecast changes. The agreed date and actual completion remain separately editable. If a link would create a cycle, the message lists the chain back to the original task. [Dependency commands](../.agents/skills/brain-plan/references/dependencies.md)

In a `task-scenario ID --forecast DATE` preview, `protected=true` marks rows where the proposed change would override your decision. If `protectedTotal > 0`, applying the scenario through the CLI leaves all cards unchanged. You can confirm an individual forecast and recalculate, or review and save the full scenario yourself through **What if…**.

## Close a cycle

Open the closure preview in an active plan. Check membership, milestones, planned starts, agreed dates, forecasts and confirmed completion dates. **Close cycle and save outcome** writes the snapshot to the plan’s own Markdown. If the underlying records change while you are reviewing it, refresh the preview before confirming.

In the browser, a snapshot row or dependency link opens the Markdown with the source highlighted. Use the card’s `obsidian://` link to open the file in Obsidian Desktop. Verify the line number and revision in the browser.

Select a row in a closed plan. **Dates at closure** shows the captured forecast and a link to the snapshot line. Expand **Current card and active plans** for today’s state of the same task. Try closing **План недели**, including **Проверить восстановление базы** in a new plan and moving its forecast to 1 December. The weekly plan retains the previous forecast. The agreed date remains 25 November in both plans. [Choose a practice plan](http://127.0.0.1:8768/#activity?view=plans)

In Codex, start with **“Show the weekly outcome before closure.”** After checking membership and dates, ask it to close the plan. For the next period, specify which work should continue. The new plan references the existing cards. The same sequence works for a week, a project or a season.
