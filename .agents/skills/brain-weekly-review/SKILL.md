---
name: brain-weekly-review
description: Prepare or save a direction-grouped weekly review of a closed Second Brain plan with evidence links for every finding, configure output format, or clarify a review fact. Подготовить или сохранить недельный обзор закрытого плана по направлениям со ссылками на основания, настроить формат или уточнить факт.
---

Run commands with `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Resolve relative paths from the working directory; clarify the vault only if ambiguous. Respond in the owner's language. Stop on denial and explain why; on unclear write outcomes check the saved issue without auto-retrying.

For agendas, digests, general reports, or versioned template series use [brain-report](../brain-report/SKILL.md) (saved closed-plan reviews also appear under **Reports**).

Before preparing a new weekly review, run [situational skill selection](../brain-personalize/references/context-skills.md) on the target closed `plan` with `operation="report"` (run `verify` before dependent saves): closed-plan snapshot rules, dates, warnings, and citations remain unchanged, and live skills never alter historical data. For reading or clarifying an old review (`weekly_review`) use `answer`.

Find the closed plan via `plan-list --status closed --match "title" --limit 5` and use its ID (asking for a review never closes an active plan).

1. Preview via `weekly-review ID --start YYYY-MM-DD --end YYYY-MM-DD --timezone "ZONE" --limit 5` (covers task events and confirmed direction/project events including `Archive/DirectionHistory/` and `Archive/ProjectHistory/` recorded before cycle close; for an open digest without closing a plan use `period-events --start YYYY-MM-DD --end YYYY-MM-DD --include-desk`). For last calendar week pass Monday–Sunday in the owner's timezone (without dates, defaults to 7 calendar days ending on close day inclusive). For snapshot links pass `--gantt-url "$ORIGIN"` using this vault's [dashboard](../brain-vault/SKILL.md) origin only (no path, query, fragment, or one-time token).
2. Page `truncated=true` via `--offset N` (returned row count). State the event period and snapshot date separately. Cite the chosen **closed** plan row or record on every conclusion including the opening sentence (cite each contributing row or split multi-task findings into bullets; if server is off give `path` and line from `sources`; check quarterly archive lines via `read PATH N N --numbered`). Distinguish `due`, `forecast`, and `completed`, noting missing sources explicitly.
3. Historical snapshots may lack task revisions; the review uses snapshot dates and logs warnings. If `warningTotal > 0`, inspect via `--warnings --limit 5` (`--offset N`). Show in chat for preview; to save, repeat verified flags with `--save` without `--warnings`, checking `saved` and `path` (`Reports/`). Cite both sources for cross-issue carryovers; pick a specific prior issue via `--previous ID` when multiple exist.

`eventCount` may include multiple effects of one decision: show each effect while grouping by `factId` across all pages; report `distinctFactCount` only when non-null (never reconstruct links by word similarity or live data).

If a live card version is unreadable, keep closed-plan rows and verifiable events of other tasks, showing a warning with the affected card path.

## Isolated Draft and Owner Confirmation

To stage a review without immediately writing `Reports/`, search, or issue lists, use a transactional draft (default `owner_review` mode):

1. Create batch: `draft create --scenario weekly-review [--intent "summary"]` -> `draftId` and `generation=0` (`approvalMode="owner_review"`).
2. Stage generation: `weekly-review <plan_id> --save --draft-id ID --generation 0` (with `--start`, `--end`, `--timezone`, `--previous`; never pass temporary loopback `--gantt-url` `127.0.0.1:<port>` or `localhost:<port>` — the UI supplies the local link on view). Returns `generation=1`, `staged=true`, `saved=false` (or `saved=true`, `staged=false`, `replayed=true` if an identical issue is already saved).
3. Inspect without vault writes: `draft show <draft_id>`, `draft diff <draft_id>` (`reviewRevision`, diff, conflicts), and `draft validate <draft_id> [--generation N] [--read-only]` (without `--read-only` moves to `validated` or `conflicted`; resolve items via `draft resolve-item <draft_id> <item_id>`). Remove unwanted drafts via `draft discard <draft_id> --review-revision REV` or `draft prune [--older-than 14] [--apply PREVIEW_REV]`.
4. **Owner-only commit (`owner_review_required`):** under `owner_review`, CLI `draft commit` (even with `--confirm`) rejects with `owner_review_required`. The owner inspects diff, warnings, and citations in `#drafts` and approves with session `reviewRevision` (`draft commit <draft_id> --review-revision REV --request-id ID --confirm` works only with explicit `allow_interactive: true` in `Settings/Drafts.md` for `--approval-mode interactive` drafts). Published issues get an `opId` undoable via `ops undo <opId>`.

External scheduler (`launchd`, no built-in daemon) runs `schedule-run --job weekly-review [--dry-run]`: reads approved settings (never auto-closes plans; returns `needs_selection` if multiple closed plans exist without an ID), builds a deterministic `job_key`, and stages an `owner_review` draft awaiting dashboard approval (re-runs return the existing draft or receipt). [macOS setup](../../../docs/macos-setup.md)

The owner can customize `title` and `group_by` (`direction` or `kind`) in `Settings/Formats/Weekly.md` YAML frontmatter (propose values and preview after edits; saved issues may hold manual edits).

"Snapshot · line N" opens the closed-plan task row in the dashboard (with `--gantt-url`); "Plan file · Cycle summary" opens the full section.

If the owner confirms a fact correction, follow the citation to the primary task, fixing dates via [schedule rules](../brain-plan/references/schedule.md) or events via [Gantt event rules](../brain-plan/references/gantt.md), re-read the result, and cite the fix line together with the original snapshot date.
