---
name: brain-person
description: Find or create a person card, merge duplicates, show confirmed roles, sources, and history, manage groups and team composition, and choose or show your own card and team. Найти или создать карточку человека, объединить дубликаты, показать роли, источники и историю, вести группы, свою карточку и команду.
---

Run commands with `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Resolve relative paths from the working directory; clarify the vault only if ambiguous. Respond in the owner's language. Verify writes by ID/path and revision; re-read on conflicts; never auto-retry an unclear write.

**Privacy.** Never read `People/*.md`, `People/Directory/*.md`, `People/Groups/*.md`, or `Settings/Owner.md` directly via `read_file`, `cat`, `grep`, or `rg`. Use only profile CLI commands. Expose personal observations only on an explicit owner request about a specific person.

For a selected `person` or `team` target, run [situational skill selection](../brain-personalize/references/context-skills.md) (`answer`, `analyze`, `prepare`, `create`, or `change` as instructed; run `verify` before dependent writes). Selection never overrides the privacy barrier or the `personal=false` default.

- For "who am I in this vault?" or "who is on my team?" run `owner-context --limit 20`, checking explicit links and membership lines (`truncated=true`: continue with `--offset N` via `nextOffset` or returned member count across all needed pages).
- For creating people, managing groups, and setting owner/team selection see [people, groups, and owner team](references/teams.md).
- For navigating org units, directory placement, and bulk sync see [org structure and sync](references/org-structure.md).
- For reconciling shared fact history across all people use [vault-wide reconciliation](../brain-vault/SKILL.md#reconcile-all-briefs-and-history).

## Search, Facts, Review, and Corrections

- Find people via `people --match "name" --limit 10` (`--direction ID`, `--team-id ID`, `--subtree`, `--placement root|directory|all`, `--status active|inactive|all`, `--leads-only`; searches full name, aliases, role, focus, contacts, and unit). Use `team-list` and `team-show ID` for groups, checking ID and explicit membership on ties. Never use full-text search to resolve profiles.
- Read facts and revision via `person ID --limit 10` (`--direction ID` for one direction, `--history` for prior versions; page `--offset N` by returned fact count).
- Use only `shared` facts by default; pass `--personal` only in an explicitly requested personal context for that person. Never leak personal facts into shared briefs or reports.
- **Directory-only scope.** Preserve stated read boundaries on every turn including follow-ups and format changes: start with `people` and `person ID`, verify by ID across namesakes, cite card + `role` / `focus`, and do not open `person-review`, search, tasks, or events if the owner restricted sources to the directory. If plans are permitted, inspect tasks via [brain-plan](../brain-plan/SKILL.md).
- **Review with work.** Run `person-review ID --start YYYY-MM-DD --end YYYY-MM-DD --limit 10` (checks facts, projects, tasks, and direction events including archives; `scope` shows period filters; may include open work by current project owner). Reconcile `summary` per section, paging `--offset N` via `nextOffset`; nested lists show first 5 hits (compare against `matchedEventsTotal` and `keyResultsTotal`; inspect specific project/KR by ID for details).
- **Output caveats.** Preserve `coverage`, unavailable originals (`sourceAvailable=false`), `undatedFacts`, and conflicting dates (`dateConflict`, `dateCandidates`; `dateBasis=arrival` marks arrival day). Distinguish name `mention`, shared `source_id`, and project `owner_id` (mentions or shared sources never prove assignment; zero hits leaves availability unverified — state missing confirmation when asked for free time or dates).
- Verify quotes against originals via `evidence ID FACT_ID` (`--personal` only on explicit personal request), showing current wording and original quote separately if they differ.
- Correct wording via `person-correct ID FACT_ID --revision REV --text "new wording"`, re-reading via `person ID` on revision conflict.
- To merge duplicates check both cards, IDs, revisions, and preview `person-merge KEEP_ID MERGE_ID --keep-revision REV1 --merge-revision REV2`, repeating with `--apply` only after explicit owner confirmation (migrates unique facts, version history, aliases, groups, owner selection, and `Sources/Processed` receipts, and archives the duplicate). Re-read the kept card and verify affected links.
