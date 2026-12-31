# People Groups and Owner Team

Run commands with `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Resolve relative paths from the working directory; clarify the vault only if ambiguous. Follow [privacy and scope rules](../SKILL.md); fetch all cards strictly via profile commands.

## Owner Context and Assignee Selection

- For "I" and "my team" run `owner-context --limit 20` (`owner`, `team`, `orgPath`, `manager`, and `subTeams` show selected cards and team hierarchy). Cite selection evidence using `path` and `ownerLine` or `teamLine` (for members, `members[].line` points into `team.path` and `members[].path` points to the person card; report `missing` if a card ID is unavailable; page `truncated` via `--offset N` by returned count).
- When selecting an assignee, check shared facts via `person MEMBER_ID` (optionally `--direction ID`) and verify roles via `evidence MEMBER_ID FACT_ID` (`path` and `start` in original), paging remaining member/fact pages if absent on page 1. Open full transcripts only on separate request via `original SOURCE_ID --start N --limit 10`. Availability and assignment require separate evidence; ask the owner if `owner` or `team` is needed and unset.
- Outside the team use `org-tree`, `org-chain ID`, and `people --team-id ID --subtree` per [org structure rules](org-structure.md).

## Managing People, Groups, and Owner Choice

- Check duplicates before creating: `people --match "name" --status all --limit 10` (reuse one ID across all groups; distinguish namesakes by ID and confirmed facts). Create via `person-create "name" --request-id KEY` (`--placement root` for inner circle, `--placement directory` for directory).
- Edit profiles by reading `person ID` and passing only changed fields to `person-update ID --revision REV` (supported on create/update: `--role`, `--focus`, `--contacts`, `--manager ID`, `--status active|inactive`, `--alias`, `--external-id`; `--clear-manager` to clear; pass all retained `--alias` values when updating aliases).
- Find groups via `team-list --match "title" --limit 10` or `team-list --person ID` (combinable); create via `team-create "title" --request-id KEY` with a unique key per creation.
- To modify a group, read `team-show TEAM_ID --limit 10` (page members via `--offset N`) and verify the new revision after every change:
  - Add/remove member: `team-member TEAM_ID PERSON_ID --add --revision REV` (or `--remove`).
  - Update fields: `team-update TEAM_ID --revision REV` (`--parent ID`, `--lead ID`, `--group-kind`, `--summary`, `--status active|archived`, `--alias`, `--external-id`; repeat `--lead` and `--alias` for full lists; `--clear-parent`, `--clear-leads`, `--clear-summary` to clear).
  - Rename: `team-rename TEAM_ID "new title" --revision REV`, verifying via `team-show TEAM_ID` (and `owner-context` `teamLine` for the owner's team; fix stale link text from prior versions by renaming to the current name).
- Set owner/team selection by reading `owner-context` and passing only changed flags to `owner-context --revision REV` (`--owner ID`, `--team ID`, `--clear-owner`, `--clear-team`; selecting a team and adding a member are separate actions). Re-read on conflict; never auto-retry unclear writes.
