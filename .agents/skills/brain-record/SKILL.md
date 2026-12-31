---
name: brain-record
description: Create or edit a note, direction, project, standalone draft, or digital environment card, save an analysis result, update briefs and events, or rename, archive, or delete a card. Создать или изменить заметку, направление, проект, отдельный черновик или цифровое окружение, сохранить анализ, обновить сводку и события, переименовать, архивировать или удалить карточку.
---

Prefix commands with `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Resolve relative paths from the working directory; clarify the vault only if ambiguous. Respond in the owner's language.

## Cards: Search, Create, Edit, and Lifecycle

Before creating or editing a card, run [situational skill selection](../brain-personalize/references/context-skills.md) (`create` on parent/`vault`, `change` on target; run `verify` before dependent writes). `--stdin` JSON: `candidates` uses `{"target":{"kind":"project","id":"ID"},"operation":"change","audience":"owner","purpose":"owner"}`; `resolve` adds `"revision"` and `"votes":{}` (never an array). On schema errors (`invalid_fields`, `invalid_decisions`), `rc != 0`, or `conflict`/`uncertain`/`needs_review`/`damaged`/`over_budget`, **stop before writing** (proceed normally on `none`/`disabled`). Standalone `Drafts/` skip selection.

If only the title is known, run `list --type note --match "title" --limit 3` and verify ID, direction, and path.

- **Create:** `create note "Title" --body="$TEXT" --request-id KEY` (`project`/`direction` as needed, `--direction ID`, `--alias "name"`). Use one key per creation; retry only with identical data.
- **Append paragraph:** read `revision` via `show ID --brief`, then `update ID --revision REV --append="$TEXT"` (single line). Keep citation/authorship, separate AI inferences, and follow event rules below. Check `line` and `changed` (`false` means already present — never claim AI authored it). Re-read after conflicts without restoring deleted edits.
- **Rewrite body:** read `show ID`, preserve manual edits, and send full text via `update ID --revision REV --body="$TEXT"`. Never overwrite a `restricted` card with an abridged version.
- **Edit field:** `show ID --brief`, then `update ID --revision REV --status "Status"` or `--direction ID` (`--detach` to unlink; projects also support `--project-start`, `--due`, `--next-step`). Change only requested fields; pass all `--alias` values when adding an alias. Fully read any field in `truncatedFields`. Manage task dates via [brain-plan](../brain-plan/SKILL.md).

Verify ID, `path`, title, warnings, and `revision`. For `--body`, check `bodyMatches=true` (accounting for line breaks); on `false` or uncertain outcome, re-read instead of blindly retrying. Follow [brain-ask](../brain-ask/SKILL.md) for quotes.

For rename, archive, delete, and promoting a desk item to a project see [card operations](references/projects.md#card-operations). For people see [brain-person](../brain-person/SKILL.md).

## Standalone Draft

Only on explicit request for a standalone draft, write plain text inside `Drafts/` (no symlinks, hardlinks, or silent overwrites; verify unchanged before edits). Exclude service markup, IDs, personal data, and copies of restricted sources; drafts do not participate in search, plans, or reports. For "save to brain" use `create`; for Inbox use [brain-intake](../brain-intake/SKILL.md). Never bypass a denial.

## Digital Environment Card

For environment card structure and project links see [environment format](references/environment.md#digital-environment-card).

## Save Analysis Result

Follow [analysis storage rules](references/environment.md#save-analysis-result).

## Brief and Project Events

For `## Коротко`, `## События`, and `## На столе` use [project commands](references/projects.md#brief-and-project-events).

## Quarterly Project Archive

Start with preview in [quarterly archive rules](references/projects.md#quarterly-project-archive).
