---
name: brain-start
description: Help a new user get started with Second Brain, initialize a vault, and save and search their first note via CLI. Помочь новичку начать пользоваться Вторым мозгом, подготовить хранилище, сохранить и найти первую заметку через CLI.
---

If asked to remember answer style, open [brain-personalize](../brain-personalize/SKILL.md) (disabled in a fresh vault).

# First Steps with Second Brain

Use `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`) with vault-relative paths; clarify the vault only if ambiguous. Respond in the owner's language.

To configure external digital environment sources after initial setup use [brain-environment](../brain-environment/SKILL.md).

When asked "Show me where to start", help the user connect or initialize a vault, save a first fact in their own words, and find it citing the exact Markdown line (ask only for missing parameters such as vault path, fact, or direction).

## Setup and Connection

- Check `second-brain --help` (installation: [macOS guide](../../../docs/macos-setup.md)). Work with one folder without registering a local server in the client.
- For a new or empty folder run `init --lang ru --with-skills` (or `--lang en`), preserving user rules on conflict and never initializing over unrelated data.
- In an existing vault start with `overview --brief`, install skills via `install-skills`, and check updates via [brain-update](../brain-update/SKILL.md).

## Save and Find Your First Note

1. If a direction is named, look it up via `list --type direction --match "title" --limit 3` (or create via `create direction "title" --request-id KEY`).
2. Save the fact via `create note "title" --body "text" --request-id KEY` (add `--direction ID` if scoped; unique key per op, reuse only with identical data).
3. Verify ID, `path`, `revision`, and `bodyMatches`, then search via `search "phrase" --brief --limit 3` (if ID and full line match, return `path` and `start`; inspect discrepancies via `show ID` and clipped lines via `read PATH N N`).
4. On owner request open the [local dashboard](../brain-vault/SKILL.md) via `work --port 0 --open-browser`.

To verify in a new chat, state the selected vault and suggest finding the note by title with a citation.
