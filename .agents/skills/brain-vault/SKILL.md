---
name: brain-vault
description: Verify Second Brain integrity, local links, card relations, and originals after Inbox triage or on request; reconcile briefs with new decisions, update briefs/history, initialize/open the web dashboard, and rebuild the search index. Проверить целостность второго мозга, ссылки, связи и оригиналы, сверить и обновить сводки и истории, открыть веб-оболочку и пересобрать поисковый индекс.
---

Use `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`) with vault-relative paths; clarify the vault only if ambiguous. Respond in the owner's language.

Run `check --limit 5` for a read-only check without saving a snapshot, add `--links` for navigation diagnostics, pass a JSON array on stdin to `verify-citations` (e.g., `[{"path":"Notes/Study.md","line":4,"quote":"sample"}]`) to check quotes, or run `read-batch --numbered` (`[{"path":"Notes/Study.md","start":3,"end":5}]`) for multi-range reads, verifying every result.

- For history archiving start with [quarterly project archive](../brain-record/SKILL.md#quarterly-project-archive).
- Rebuild the search index via `rebuild`.
- For an empty folder see [first start](../brain-start/SKILL.md); install/update skills in an existing vault via `install-skills`.

## Local Dashboard

When asked, launch `work --port 0 --open-browser --lang ru` in a separate terminal (pass `--lang en` for English UI). The browser opens a one-time owner URL while stdout prints the regular address (if the browser fails to open, the owner can run `work --port 0` in their own terminal). Never publish the owner token URL; leave the process running; to restart, stop only your own process and open the new URL. The dashboard is optional for CLI and Obsidian workflows.

## Check the Vault

Save a snapshot via `check --snapshot new --limit 5` (`check --limit 5` without `--snapshot` checks live files without saving; `check --links` without `--snapshot` checks navigation). Also available in the UI under **Overview → Check Vault**.

Report completion time `checkedAt`, status, `checked` counts, and `issues.total`. On issues, state path, line (`line: 0` = whole file/folder), and cause of the first issue; on `incomplete`, note unread portions. Page through the same snapshot via `check --snapshot ID --limit 5 --offset 5`; on `snapshotWarning` or `snapshotReadError`, report the warning and re-run with `snapshot="new"` if needed (CLI exits 0 on `ok`, 1 on `issues`/`incomplete`).

Report coverage shows `checked.reportIssues`, `reportSources`, `unavailableReportSources`, and `skippedReports` (list caveats if non-zero). If `transaction.pending` is present, report the pending recovery change without deleting the log. On `report.evidence`, inspect the issue and its sources per [report approval rules](../brain-report/SKILL.md#save-draft-and-approve-issue).

For `scope="vault"`, `sync` checks linked state files (`Settings/State/` and `Archive/State/`): unique anomaly groups (`conflicts`/`state.sync_conflict`, `damaged`/`state.structure`, `orphans`/`state.orphan`, `drift`/`state.pair_drift`), `uncertain` warnings (`state.uncertain`), and `complete` (`complete=false`: check `incompleteFields` and never claim a clean state). In `overview --attention`, `lastCheck.sync` shows the latest snapshot summary without re-scanning archives.

Scheduled external health checks (`launchd`, no built-in daemon or auto-install on upgrade) use `schedule-run --job health-check [--dry-run]`: reads approved scheduler settings (`--dry-run` checks without snapshot or lock), and on run executes `check --snapshot new` saving only the cached snapshot and safe summary (`job`, `status`, `snapshot`; exit 1 on `issues`/`incomplete`). [macOS schedule setup](../../../docs/macos-setup.md)

## Local Operation Log and Recovery

Inspect the local operation log via `ops`:
- `ops list [--limit N] [--offset N]` — recent operations (`limit` 1–100, default 20) and pending-intent counts (strictly `personal=false`, no `--personal` flag).
- `ops show <op_id> [--diff] [--limit N] [--offset N]` — safe metadata, guards, undo availability, and paged text diff (16 KiB UTF-8 chunks; `People/` private fragments stay hidden outside authorized `#ops` UI).
- `ops undo <op_id>` — **preview** first (`canUndo`, `previewRevision`, `conflicts`, `entryCount`, `originalPreserved`), then apply with both keys: `ops undo <op_id> --apply <previewRevision> --request-id <ID>` (no `--force`; report `conflicts` on conflict; pass an `ops.undo` ID to redo).
- `ops recover` (preview) and `ops recover --apply` — safely finalize proven `PREPARED` intents and clean own markers without reverting others' edits (`INCOMPLETE` incidents are resolved manually by the owner via `ops recover --resolution keep_current --incident-id <ID> [--op-id <OP_ID>] --apply <previewRevision>` or `#ops`).
- `ops detach [--apply]` — detach stale `operations.sqlite3` after restoring a vault from backup into the same folder (moves old DB to archive without deleting).
- `ops gc [--apply <previewRevision>] [--keep-days N] [--keep-count N]` — preview and prune stale versions outside the retention window and active undo chains.

After quarterly archiving, a full `check` verifies quarter files against project checksums and link pointers; on `project.archive`, reconcile archive file and project card against pre-move state and check old quotes via `read PATH N N` or `report-source ID --index N` ([project archiving](../brain-record/SKILL.md#quarterly-project-archive)).

In Inbox receipts, `check` covers only that source; run `check` for the whole vault ([Inbox queue](../brain-intake/references/queue.md)).

## Check Links

Run `check --links` separately (scans public cards, pointers, and folders while skipping private profiles). Report date, `checked`, `issueCounts`, path, and line. `link.missing`, `link.ambiguous`, and `link.anchor` denote missing target, ambiguous target, and missing heading/block; on `link.moved`, open the `redirect` target confirmed by closed-plan line ID; verify `link.identity` manually; placeholder examples count separately under `examples`. Each `--offset` page runs a fresh scan.

Before renaming or deleting use [card preview](../brain-record/SKILL.md) and `find-references ID` (or `record-archive ID --revision REV` without `--apply`), showing affected links and keeping captions/anchors intact without editing closed snapshots, issues, or originals. Verify vault integrity and quotes separately via `check`.

## Recover Processed Materials

For missed history, dates, attribution, or stale open `triage` items use [Inbox recovery](../brain-intake/references/queue.md#recovering-processed-items) (`inbox-history`, reversible via `history_undo`). Branch `kind="triage"` inspects the job log: steps with `actions[i].kind == "triage"` remain explicit `owner_question`s and never auto-close, while failed steps (`actions[i].kind != "triage"`) classify as `triageKind="technical"` with `reasonCode` and `retryable` or close safely with `close=true` + evidence. Reconcile events with originals, prior decisions, and live cards, comparing report link availability before/after (reconciling briefs never replaces archive checks).

## Reconcile Briefs with New Decisions

Use read-only mode when asked only to find discrepancies: check `project-updates ID --limit 3` for selected projects/directions, comparing `## Коротко` against dated events and primary sources. On instruction, fix [clearly outdated briefs](../brain-record/references/projects.md#brief-and-project-events) by revision, noting unchanged items and why.

If [new Inbox items](../brain-intake/references/queue.md) are also being triaged, route disputed lines to `triage` with a clear question while applying confirmed lines in the same `inbox-apply` and checking `inbox-triage`. When two already-saved cards conflict during an update, leave a [two-card question](../brain-intake/references/queue.md#reconciling-two-cards) via `inbox-triage --ask` preserving prior decisions without fabricating an arrival, and apply remaining unambiguous edits.

## Reconcile All Briefs and History

Run `refresh-all` only when instructed to update everything (writes vault-wide immediately; `--limit`/`--offset` page only the issue list while every call re-runs the pass; zero `issues` does not guarantee semantic consistency; untriaged Inbox stays queued).

For projects, `refresh-all` relies strictly on explicit events, triage receipts, quarterly archives, card fields, direction rules, and structured state (free prose in ordinary notes is never extracted). For tasks (including milestones and unplanned tasks), it uses events, completions, and dated readiness entries; for people, shared-fact edit history; closed plans, report issues, and manual wording remain untouched.

Report `changedCards` out of `totalCards`, added events, updated briefs, and logged person-fact edits (`cards` and `details` for specifics; inspect `example` ID and link if given; report card and cause from `issues.items` if `issues.total > 0`; compare counts and revisions to verify idempotency).

- Targeted checks/edits: [project events](../brain-record/SKILL.md#brief-and-project-events), [Gantt row](../brain-plan/references/gantt.md#summary-and-feedback-queue), [person history](../brain-person/SKILL.md).
- Open plans, objectives, and KRs: [row-by-row from sources](../brain-plan/references/gantt.md#gantt-row-briefs-and-history) and [task readiness estimates](../brain-plan/references/readiness-estimates.md).
