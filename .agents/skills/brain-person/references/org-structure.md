# Organization Structure and Directory Sync

Run commands with `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Resolve relative paths from the working directory; clarify the vault only if ambiguous.

**Privacy.** Never read `People/*.md`, `People/Directory/*.md`, `People/Groups/*.md`, or `Settings/Owner.md` directly. Access cards and owner context only via [brain-person](../SKILL.md); keep personal observations hidden unless explicitly requested.

## Navigating the Organization

1. For decisions about the owner or team membership, inspect explicit links and lines via `owner-context --limit 20` with pagination.
2. For colleagues and org units choose the matching command:
   - `org-tree --depth 3` shows the unit tree (`--root-id UNIT_ID` for a subtree, `--include-inactive` for archived nodes, `--include-members` for members).
   - `org-chain ID` shows the reporting chain from a person or group, effective manager (explicit `## Руководитель` overrides group `lead` or parent), direct reports, and sub-teams (`--include-peers` for peers).
   - `people --match "name" --team-id ID --subtree` searches name, aliases, `role`, `focus`, `contacts`, and unit title.
   - Inspect a group via `team-list` then `team-show ID`, verifying membership by explicit link.

## Two-Tier People Card Layout

- `People/<Name>.md` for the owner, direct team, and inner circle (`--placement root`).
- `People/Directory/<Name>.md` for wider colleagues and staff (`--placement directory`; compact cards omit empty `PerfRew` and `## Личные наблюдения` sections).
- When a person moves departments, their file **is never moved** — only the membership link in `People/Groups/*.md` updates. Existing root `People/` cards never auto-migrate to `People/Directory/`.

## Receiving Arbitrary Org Structure

1. For Excel, Word, PowerPoint, PDF, or Keynote files use [brain-intake](../../brain-intake/SKILL.md) and `extract-text PATH` (or `inbox-read PATH` for text Inbox items). Process large companies unit by unit in `upsert` mode.
2. Build the `org-sync` JSON payload:
   - `units`: array of `{unit_path: "Company / Division / Dept", group_kind?: "company"|"division"|"department"|"team"|"group", summary?, aliases?, external_id?, status?}` (or `name` + `parent_path_or_id`; nodes along `unit_path` are created automatically).
   - `people`: array of `{name, aliases?, role?, focus?, contacts?, units?: [...], lead_of?: [...], manager?: "...", external_id?, status?: "active"|"inactive", placement?: "directory"|"root"}` (represent matrix reporting via `units`, adding `manager` when direct manager differs from unit `lead`).
   - Choose `mode`: `"upsert"` (add/update branch leaving other units intact) or `"full"` (full-company sync marking absent staff `status: inactive` without deleting files).
   - Keep `default_placement="directory"` so new colleagues land in `People/Directory/` while existing inner-circle cards remain at `People/` root.
3. Request a dry-run preview (no writes):
   - Pipe JSON via stdin to `org-sync --mode upsert --default-placement directory` or pass `--payload-path` with an absolute path to a permitted external JSON file (`--mode full` for full sync; optional `--source-path` for history).
   - Show the owner the summary (`createUnits`, `updateUnits`, `createPeople`, `updatePeople`, `moveMemberships`, `markInactive`), plus all `ambiguous` (namesakes without `external_id`) and `cycles` (auto-merging namesakes is forbidden — clarify `id` or `external_id` with the owner on `ambiguous`).
4. Confirm and apply:
   - After confirmation repeat the exact command and payload with `--apply PLAN_HASH` from `planHash` (re-preview if the plan changed).
   - Applies atomically: `## Общие факты`, `## Личные наблюдения`, manual notes, and `PerfRew` in existing cards stay untouched. Verify tree and membership; never auto-retry unclear writes.
5. Check `owner-context` and update only changed fields via `owner-context --revision REV --owner ID --team ID` if instructed.

## Targeted Editing

- Update a unit via `team-update TEAM_ID --revision REV` or a person via `person-update PERSON_ID --revision REV`; see parameters and verification in [people and groups](teams.md#managing-people-groups-and-owner-choice).
