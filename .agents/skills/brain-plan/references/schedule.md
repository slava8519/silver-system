# Agreed Due Date, Forecast, and Completion

## How to Change a Date

If task ID and new date are known, start with a preview; otherwise locate via `task-list --match "title"`. Check current dates or compute from prior dates via `task-schedule ID` (blank = unset). Change one date at a time:

| Change | Preview |
|---|---|
| New agreed due date (`due`) | `task-due ID --date 2026-11-26 --reason "Owner agreed on Nov 26."` |
| Shifted expected date (`forecast`) | `task-schedule ID --forecast 2026-11-27 --source "Notes/Plan.md" --line 8 --quote "New check forecast: Nov 27, 2026."` |

- Change `due` only on explicit agreement with verified evidence (if from a doc, include path and line in single-line `--reason` <= 600 chars; `task-due` has no source/confirm flags; pass `--correction` for typos, `--clear` to remove).
- For `forecast`, read the full source line and cite the forecast excerpt (with `date_basis` and `span: [start, end]` if the date phrase repeats in the quote). The agent interprets date semantics vs due/report/completion while core validates link, calendar date, `date_basis`, and manual protection. When updating from a source, [check prior forecast decisions](../../brain-intake/references/queue.md#meeting-forecast) including manual clears. For an agent-computed forecast omit the quote and explain in `--reason`; use `--clear-forecast` to remove. Forecast never alters `due` or proves `completed`.

Core protects manual forecasts (including cleared ones), explicit owner decisions (`--owner-confirmed` / `ownerConfirmed=true`), and card-vs-history mismatches. On denial check `task-history ID --field forecast --limit 1`. Minutes quotes or "customer agreed" alone never override protected decisions — continue independent edits, and add `--owner-confirmed --reason "owner decision"` to preview and apply only after direct owner confirmation of that specific change/clear (actor stays `ai`, history logs `ownerConfirmed=true`).

1. Check ID, `before`, `after`, dependencies, conflicts, and `plans` (page `truncated` via `--offset` verifying `revision`). Stop here for preview-only or `changed=false`.
2. When instructed to write, repeat the exact command adding `--apply REV` from preview `revision` (re-read task and source on conflict; always run a fresh preview for a second date).
3. For routine edits the write response suffices: verify ID, `changed`, `change.revision` vs preview, `change.after` vs current `due`/`forecast`, and evidence (never count `replayed` as new; on unclear outcome check `task-history ID --field all --limit 1` without retrying).

On multi-plan impact requests, risks, or warnings, check `plan-show PLAN --task ID` across affected active plans (ID, path, three dates) and cite filled line numbers (`dueLine`, `forecastLine`, `completedLine` from `task-schedule ID`).

## Planned Start and Baseline End

For shared tasks call `gantt-row TASK` (`--plan` on a task is valid only with `--work-events` for initiative work events). Stop on denial.

Read planned dates via `task-history TASK --field start` and `--field baseline`. After explicit owner decision set start via `task-schedule TASK --start 2027-01-21 --reason "After pickup" --owner-confirmed` (or `--baseline`, `--clear-start`, `--clear-baseline`). Source-based dates require a verified quote stating explicit intent and full date (e.g., "Planned start 2027-01-21"); message or forecast dates never prove start or baseline. Preserve manual decisions unless explicitly changed; verify `predecessors`, `successors`, and `conflict`, then repeat with `--apply REV` (actor stays `ai`).

## Completion

- **Completion (`completed`)** always requires evidence: pass `--source`/`--line`/`--quote` confirming both outcome and date to `task-schedule ID --completed YYYY-MM-DD`, or `--owner-confirmed --reason "what owner confirmed"` if the owner directly stated completion and date (same for corrections or `--clear-completed`).
- Forecasts and completions may cite a shared original in Inbox, project, or note. Date role (`start`, `baseline`, `due`, `forecast`, `completed`) is determined by the flag and verified by the agent across the full line (e.g., in "April 15. Delivery forecast April 25, due April 20", forecast is April 25; when multiple dates or repeated phrases appear in one quote, pass explicit `date_basis`, and `reported_basis` for message date, with `span: [start, end]`).
- For `completed`, verify full task scope and continuation lines (e.g., "Check finished" followed by "Three more remain" means update readiness for the completed stage and keep `completed` unchanged).
- Cite an exact verbatim quote with the completion date (use `date_basis` with a source anchor date for abbreviated/relative dates); clearing completion requires rationale and retraction/reopen evidence. On ambiguity check processed Inbox, originals, and history. Without evidence keep the date or empty field — 100% readiness never dates completion, and message date is never a substitute. [When an owner question is needed](readiness-estimates.md#what-to-report-to-the-owner).

## How to Check Schedule Changes

Compare all three fields via `task-history ID --field all --limit 3` (`histories` gives per-field `total`, `offset`, `items`, `nextOffset`, newest edit first; pass all offsets via `--due-offset`, `--forecast-offset`, `--completed-offset` with unchanged filters, restarting if `taskRevision` changes; raise `--max-chars` up to 40,000 bytes if large source events clip).

For a point-in-time check pass `--as-of` with date, time, and UTC offset (`recordedByCutoff` checks `recordedAt`; `receivedByCutoff` checks `sources[].evidenceAt`, inclusive; later events are shown for reconstruction; `current`/`currentLine` reflect live state). In `completed`, inspect `eventDate` and later corrections/clears (`ownerConfirmed` alone never dates a decision; inspect readiness date, author, and evidence separately via `gantt-row ID`). If `null`, timestamp is unknown — never infer it from filename, mtime, or entry order; if a meeting only reported prior completion, state the upper bound. Keep boundaries and citation links in concise answers.

For one field call `task-history ID --field due|forecast|completed --limit 5` (advance `--offset` by returned count on `truncated=true`), preserving before/after values, path, and revision (`domain` and `revision` for machine events; cite Markdown lines only with positive line numbers).

`task-schedule ID --history` merges only forecast and completion; never guess missing prior dates.

On `sources[].unavailable`, report the unavailable source, verify links via `check`, and re-open history after restoring the citation.
