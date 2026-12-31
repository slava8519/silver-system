---
name: brain-report
description: Prepare one-off or periodic reports (weekly or meeting summaries, 1:1 prep, agendas, digests, decision briefs, test results, project status, retrospectives), find issues, create series, edit templates, and run editorial review. Подготовить разовый или периодический отчёт, 1:1, повестку, дайджест, записку для решения, итоги проверки, статус, ретроспективу, найти выпуски, вести серию и шаблон.
---

Templated issues and letters follow a report template, series, and audience rules; free-form letters without a template use `prepare`. To normalize canonical terms and `outputForm` before assembling an issue, use [Glossary](../brain-personalize/SKILL.md#glossary) (`glossary lookup --stdin` with `directionId`/`projectId`, `dataOnly: true`): apply only `active`, never guess `proposed` candidates, never alter past issues on glossary edits, and never leak personal notes to external audiences.

Before preparing a new issue or templated letter (`report_template`, including templated agendas and 1:1s), run [situational skill selection](../brain-personalize/references/context-skills.md) with `operation="report"` (and `verify` before dependent saves) in target priority: `report_series` -> explicit report target -> `report_template` version -> `vault` for a general report (handle multiple explicit same-level targets separately). For free-form letters/messages **without** `report_template`, use `operation="prepare"` with `purpose="deliverable"` ([context skills](../brain-personalize/references/context-skills.md), [brain-person](../brain-person/SKILL.md)). For another recipient in `report` or `prepare` pass `purpose="deliverable"` and never include internal skill IDs, titles, or bodies in the output; preserve required template fields and citations. Viewing a past issue (`report_issue`) uses `answer` without altering it.

# Reports from Vault Records

Use `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`) with vault-relative paths; clarify the vault only if ambiguous. Respond in the owner's language. Verify writes by ID/path and revision; re-read on conflict; never auto-retry unclear writes.

Never read `People/*.md` or `Settings/Owner.md` directly; use `person ID` without `--personal` for shared facts. For a weekly review **from a closed plan snapshot** use [brain-weekly-review](../brain-weekly-review/SKILL.md).

For the Gantt **Report** tab use [monthly plan report](../brain-plan/references/gantt.md#monthly-report) (`gantt-report PLAN_ID`), saving sourced fragments or snapshots only on separate instruction and preserving manual owner wording.

Distinguish template, series, saved issue, and primary note (`report-show ID` for an issue). On comparisons inspect all relevant pages, unique IDs, omitted dates, and tied maxima; separate reporting period, save state, editorial status, and actual delivery; verify catalog completeness before negative claims (title search checks titles only).

Find issues via `report-list --match "title part" --limit 5` (page `truncated=true` via `--offset N` from `nextOffset` or returned count). Verify citation `N` (0-based `href` index) via `report-source ID --index N` (returns live `path` and `line` even if archived into quarterly history; on `available=false` reconcile saved quote and source separately).

`releaseDate` on a historical issue marks known release date; reporting bounds and card creation time are read separately (a series may include archived undated issues).

## Choose a Standard Format

Built-in templates exist even in an empty vault; search via `report-template-list --match "meeting" --limit 5` (`--origin custom` vs `--origin builtin`, including owner edits; inspect via `report-template-show ID`).

- **Weekly direction summary (`weekly-direction`):** find direction (`list --type direction --match "title"`). "Last week" means the previous calendar week in the owner's timezone; for the current week state the latest data date. Fetch confirmed direction/project events (including `Archive/DirectionHistory/` and `Archive/ProjectHistory/`, plus `## На столе` with `--include-desk`) via `period-events --start YYYY-MM-DD --end YYYY-MM-DD --direction ID --include-desk`, and check `overview --states --direction ID` + `project-updates ID --start YYYY-MM-DD --end YYYY-MM-DD` (overview shows latest state only — check remaining week events in sources before claiming coverage). [brain-overview](../brain-overview/SKILL.md)
- **1:1 prep (`one-on-one`):** find person via `people --match "name"`, gather facts via `person-review ID --start YYYY-MM-DD --end YYYY-MM-DD` (or `person ID`). Start first meetings with expectations; phrase questions from the preparer's perspective; include only sources appropriate for both parties (no `--personal` — citations expose neighbor lines and path; share personal notes separately in owner chat if explicitly asked). [brain-person](../brain-person/SKILL.md)
- **Topic agenda (`topic-agenda`):** gather decisions and constraints, state target outcome, turn gaps into questions, and order by discussion flow (use topic records if no prior meeting exists).
- **Meeting summary (`meeting-summary`):** start from minutes/transcript, verifying agreed proposals, action owners, and deadlines (an agenda item alone never proves a decision).
- **Decision brief (`decision-brief`):** extract options, constraints, and comparison criteria (or decision rationale if already chosen).
- **Test results (`test-results`):** pull conditions and observations from test logs, stating sample/period/run and comparing pre-set pass criteria against actual results.
- **Project status (`project-status`):** read `show ID --brief` and `project-updates ID` pages (for series compare against previous issue), plus agreed `due`, `forecast`, and `completed` on linked tasks. [brain-record](../brain-record/SKILL.md) · [schedule](../brain-plan/references/schedule.md)
- **Retrospective (`retrospective`):** compare initial expectation vs recorded outcome, check explanation evidence, propose a future change, and cite the agreement record for any adopted action.

`period-events` filters by event day by default (`--date-field event`); pass `--date-field reported` for "what was reported this week", checking `coverage.dateBasis`, `reportedOn`/`reportedEvidence`, and `date`/`dateEvidence` separately (undated events can appear by report date; split parts count as individual facts — read parent text via `project-updates ID` unfiltered using `splitFrom`).

`period-events` returns sourced events in `items` and `groups` (read `groups` on every page to end, counting each event once and verifying excerpts via `read PATH N N --numbered`).

Deduplicate shared `factId` entries in `period-events`, reading all `effects` to show per-project consequences (`coverage.datedMatches` counts merged matches; `coverage.datedEntries` counts raw entries; never sum overlapping slices; identical date+phrase never merges entries, including in closed reviews).

Always report `coverage.undatedEvents`, scope, and incomplete coverage (paging `undated.nextOffset`; zero dated hits with gaps never proves absence of work). Check [arrivals and meetings](../brain-overview/SKILL.md#arrivals-and-meetings) and prior open actions; preserve old snapshots on late date clarifications.

## Assemble an Issue

When changing response shape, check every row against the source list without dropping exclusions, label what each date refers to, clarify ambiguous issues/trials if choice affects output, and separate delivery confirmation from editorial status.

Event period and data freshness cutoff may differ (pass `--as-of YYYY-MM-DD` when confirmed; save time is separate).

1. Confirm audience, topic, format, and period bounds from request or series (`report-template-list --limit 10`; for series run `report-series-list` then `report-series-show ID`, checking `nextStart`, `nextEnd`, and saved issues). For series/template creation or edits see [series and formats](references/formats.md).
2. Read the target template version via `report-template-show ID --version N` (audience, tone, Markdown structure). For an ongoing series read the **previous issue of that series** (`report-list --series ID`, `report-show PREV_ID`; for backdated runs compare against the preceding period; first issue starts from available facts).
3. Gather verified evidence via [brain-ask](../brain-ask/SKILL.md) and [my team](../brain-person/references/teams.md) (`search "phrase" --include-history --brief --limit 5` or `--history`; `project-updates ID --limit 5 --offset N`). Cite actual `path` including `Archive/ProjectHistory/`, verifying lines, dates, units, and owner-named materials (file mtime never proves event date; after a skipped meeting cover changes since the last held one; check open questions from the prior issue and confirm changes in primary sources).
4. Draft text matching the template's headings, vocabulary, lists, and labels (lead digests with outcomes + significance; frame agenda items as decidable questions with choice facts; note partial coverage or single observations; never fabricate events for empty required sections — state the gap per owner rule).
5. Build the citations JSON array (`claim`, vault-relative `path`, 1-based `line`, verbatim `quote` per key claim) and validate via `verify-citations` on stdin in batches <= 20 keeping original indices (warn without silent truncation if > 60 citations; keep inline links if template requires them; omit internal notes from reader-facing prose).
6. Check draft against template and sources (see [editorial review](references/review.md) for independent or complex issues). Show in chat if asked for preview; to save run `report-save "Title" --template ID --template-version N --template-revision REV --request-id KEY --body-file - --sources-file "$SOURCES"` (Markdown on stdin, citations JSON outside vault; or repeat `--source "PATH" N "QUOTE"` for short lists; pass `--series ID`, `--start YYYY-MM-DD --end YYYY-MM-DD`, `--as-of YYYY-MM-DD` as needed; reuse key on retry; inspect existing issue and manual edits on conflict). Re-read via `report-show ID`, return Markdown link, and note coverage limits.

## Save Draft and Approve Issue

Before editing or finalizing check `evidenceWarning`; if set, show the warning and [check the vault](../brain-vault/SKILL.md#check-the-vault), comparing Markdown and issue state against backup without dropping citations or approving broken evidence. Take `revision` from a fresh `report-show ID` (covers both Markdown and citation state); leave legacy unstatused issues untouched.

- **Save draft:** add `--draft` to `report-save` (reserves the series period; link to **Reports → Issues → Status → Drafts**, **Finalize Issue**).
- **Finalize:** `report-finalize ID --revision REV` re-verifies citations (if any became unavailable, re-read and show original quote; only after explicit owner decision to publish with caveats pass `--reviewed-unavailable 1 3` with 1-based citation indices, stored on the issue card).
- **Edit body:** read `report-show ID`, send updated Markdown on stdin to `report-edit ID --revision REV --body-file -`, and re-read to verify text, status, and citations (reconcile on conflict; UI: **Reports → Issues → Edit Text**).
- **Finalize existing draft:** find via `report-list --status draft --match "title part"`, read `report-show ID`, check citations, run `report-finalize ID --revision REV`, verify `editorialStatus` and re-read via `report-show ID` returning the same Markdown link (check manual edits on conflict).
