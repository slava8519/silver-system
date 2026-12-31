---
name: brain-overview
description: Check meeting and arrival dates, find where to resume uploads, inspect project or direction materials, and show briefs, statuses, deadlines, events, next steps, and relation maps with evidence. Узнать даты встреч и поступлений, с какого дня продолжить загрузку, сверить материалы и показать сводки, статусы, события и карту связей с основаниями.
---

Prefix commands with `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Resolve relative paths from the working directory; clarify the vault only if ambiguous. Respond in the owner's language. Never read `People/*.md` or `Settings/Owner.md` directly.

For local domain terms use [Glossary](../brain-personalize/SKILL.md#glossary) (`glossary lookup --stdin`, `dataOnly: true`): take `outputForm` only from `active` entries and never guess `proposed` candidates. After identifying one target (by known ID immediately; never run selection across all search hits), consult [situational skill selection](../brain-personalize/references/context-skills.md) before answering (`answer` for facts, `prepare` for next-step routing/drafts, `analyze` for assessment/comparison).

For vault counts, attention summaries, direction/project states, and the relation map read [overview reference](references/overview.md).

For events in a date range call `period-events --start YYYY-MM-DD --end YYYY-MM-DD`. Show dated events separately from `coverage.undatedEvents` (`undatedComplete=false` means incomplete coverage with gaps in `undated`). An empty range never proves absence of work; never assign undated events to the selected week.

## Arrivals and Meetings

For meetings run `overview --arrivals --materials --kind meeting --arrival-view table --project-title "Title" --limit 20` (or `--direction-title "Title"`). Pass one exact title, or `--project ID`, `--direction ID`, or both IDs. On name collisions check `list --type project --match "Title"` or `--type direction`.

- **Boundary** — `--arrival-view boundary` with no date filters. Report every `latestMeeting` with arrivals, and `latestArrival` separately. Unless full-day completeness is verified, resume from `resume.ifUnverified` while deduplicating by content; start at `resume.ifComplete` only with proof of a complete day. Without a date, the boundary is unknown. Note `earlierGapsPossible`; gaps in `meetingCalendar.gaps` do not prove lost files.
- **List and counts** — `--arrival-view table`. Local arrival dates `--received-from`/`--received-to` and meeting dates `--meeting-from`/`--meeting-to` are inclusive and independent. `selection.total` counts distinct `sourceId` values across all pages. Report `selection.unknownCount` and relevant `unknownItems` with reason `missing` separately.
- **Dates already verified.** Cite `meetingDateQuote` via `originalPath` or `path` and `meetingDateLine`. For arrival time use `receivedAt` with offset and `dateBasis`, citing `dateSource` or `receiptPath` with `sourceId` substituted. Call `read PATH START END --numbered` only for extra content, conflicts, or explicit re-verification. If `sourceAvailable=false`, do not assert contents.
- **Follow-ups.** If more rows are needed and `truncated=true`, continue with `--offset N` from `nextOffset`. When narrowing dates, recompute locally if both lists are complete and current; exclude mismatches, keep rows lacking the required date as candidates, and re-query when widening or changing sources. Preserve `selection.filters` and `--as-of`. `meetingDate` is extracted from metadata or leading lines without being blocked by `kind` (`--kind` is a non-blocking hint).
- **Coverage.** Check `scope.complete`, `scope.unknownCount`, pre-filter `coverage`, and global `vaultArchive`. Warn about `coverage.unclassifiedCount` outside the kind filter without adding them to counts. An arrival proves neither authorship nor upload completeness. Give only requested details and material caveats.

Lead with a one-sentence answer followed by compact lines. For lists, keep names and state shared fields and filters once; include full IDs on request or to disambiguate matching names, and omit hashes in links. For quotes and on request cite path and line for every source; in follow-ups state changes and requested totals.
