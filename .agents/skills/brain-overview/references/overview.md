# Vault Overview

Follow [main skill rules](../SKILL.md). Prefix commands with `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Resolve relative paths from the working directory; clarify the vault only if ambiguous. When asked to open Overview or the Relation Map in the UI, use the [local dashboard](../../brain-vault/SKILL.md).

## Structure and Attention

- `overview --brief` returns card counts (`--direction ID` scopes to one direction). Look up unknown IDs via `list --type direction --match "title" --limit 3` (or `--type project`), verifying type, title, and path; disambiguate multiple matches.
- `overview --attention` returns morning counts: new Inbox items, open owner questions, overdue/lagging/upcoming tasks, unprocessed Gantt edits, directions needing history archival (`directionsNeedArchive`), and last vault check status.
- If `complete=false`, list the caveats from `incompleteFields` (where counts mean "at least" and `null` means unknown). Show received signals and inspect `conflictingTaskIds` via `check --limit 5` before reassuring the owner.

## Direction and Project States

- `overview --states --limit 5` (optionally `--direction ID`) returns direction briefs and recent events; page `truncated=true` via `--offset N`.
- In `briefs`, the direction's own `## Коротко` takes priority; if empty, up to two briefs from linked projects/tasks are shown (active before closed) — attribute each finding to its project or task. `desk` and `deskCount` show current items from the direction's `## На столе`.
- For `latest`, cite the event date and `source.href` preserving line and revision. On card edits, re-read the overview and verify the new source. With `hasUndated=true`, report undated items separately; when `latest` is empty and multiple undated events exist, order is unknown.
- List a direction's projects with `list --direction ID --type project --limit 5`; inspect folder inventory with `overview --folders --limit 10 --offset N` (`count` counts cards, `files` counts visible regular files including subfolders, skipping hidden files and symlinks).
- For a specific project or direction call `show ID --brief`. Cite values with path and line from `fieldSources`; mark missing due date or status as unset. Canonical project state is in `statusGroup` (`active`, `planned`, `on_hold`, `done`, `cancelled`; custom text in `status` yields `statusGroup: "unknown"` and remains open/visible). Verify lines with `read PATH N N --numbered`.
- `projectUpdates` contains current `## Коротко` (`brief`), `## На столе` (`desk`, `deskCount` / `deskTotal`), up to three recent `events`, and `total` count. Full chronology including quarterly/monthly archives comes from `project-updates ID --limit 5`; older snapshots use [history search](../../brain-ask/SKILL.md). Note an empty brief, and answer "what changed?" from dated events.

When multiple events share a date, overview preserves the project log order and shows sources for that day. If files share an ID, overview and map list conflicting paths; open valid cards by ID.

## Relation Map

Request only the needed slice of the map:

- Overview directions: `map --limit 5`, paging via `--offset N`.
- Search by title/alias: `map search "Title" --limit 3`, checking type, path, and stable ID on matches.
- Neighbor groups: `map focus ID`, then `map group KEY --id ID --limit 5` where `KEY` is `directions`, `projects`, `notes`, `tasks`, or `plans` (supports `--match "text"` and `--offset N`). Follow neighbors only if needed for the answer.
- Unassigned or broken direction links: `map group unassigned` (valid for notes without a direction) and `map group broken`.
- Verify relation evidence via `map source ID N --revision REV` using `source.id`, `source.line`, `source.revision` (re-read after edits). State link kind, path, and line; membership in a closed plan refers to that plan's snapshot.

## Arrivals and Meetings

Follow [arrivals and meetings in SKILL.md](../SKILL.md#arrivals-and-meetings) for routing and local re-use rules.

### Commands and Modes

- Meetings: `overview --arrivals --materials --kind meeting --arrival-view table --project-title "Title"` (or `--direction-title "Title"`). For upload boundary, switch `table` to `boundary` with no date filters.
- A supplied title must uniquely match one card of the selected type (case-insensitive, trimmed); never mix a title with another title or ID. With known IDs pass `--direction ID`, `--project ID`, or both to intersect; when continuing by ID use `scope.direction` and `scope.projectId` (and `selection.filters` for `table`).
- For `table` omit `--resume`. Dates use `YYYY-MM-DD`; one bound is valid (`--received-from`, `--received-to`, `--meeting-from`, `--meeting-to`). `meetingDate` is parsed from metadata or leading lines of any text arrival regardless of filename keywords and without blocking on `kind` (`--kind meeting` is a non-blocking hint). Instead of a received range, pass `--day YYYY-MM-DD` or `--day undated`.
- Group by day with `overview --arrivals`. The feed `overview --arrivals --materials` without `--arrival-view` supports `--resume` and combining overall maxima with date filtering (scope by ID).

### Evidence and Limits

- Reconcile row counts and IDs. `selection.kinds` covers all exact matches; totals cover the entire selection even on a partial page. Keep all other filters unchanged when advancing `nextOffset`. In `boundary`, maximum markers and `missing` may coincide on one material. `meetingCalendar.gaps` lists inclusive gaps between known meeting dates; `gapsTruncated=true` requires `table` rows for the full calendar.
- `scope.matched` and `scope.unknownCount` may overlap on partial links (`scopeLine` is the link source). Vault-wide dates do not determine a project's date. Pre-filter metrics are `coverage.count`, `firstDay`, `lastDay`, `undatedCount`, `coverage.unavailableCount`, and `coverage.meetingsWithoutDate`. If `coverage.unclassifiedCount` is non-zero, warn about unavailable originals outside the kind filter without inferring their kind or adding them to totals/gaps.
- `dateBasis="folder"` reflects macOS folder addition time; `"capture"` reflects intake capture registration. For receipts substitute `sourceId` into `receiptPath` unless `dateSource` is given; never pass `Sources/Arrivals/` to `read`. An arrival proves neither who created/uploaded the file nor when it was processed.
- Pass `--as-of` with UTC offset for a cutoff check: `receivedByCutoff` compares arrival time inclusively without filtering (`null` = unknown time). Version availability and human awareness require separate evidence.
- For processing status check `inbox-new` and `inbox` per [brain-intake](../../brain-intake/SKILL.md) before claiming no uploads occurred. Leave this register via [brain-ask](../../brain-ask/SKILL.md) only for broader vault questions.
