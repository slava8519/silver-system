---
type: doc
schema_version: 1
updated: 2026-12-15
status: active
---

# macOS Setup Guide

Install `second-brain` once on your Mac and point it at any vault folder with `--vault`. You do not need to copy `.runtime/` into your vaults.

## Prerequisites

- Python 3.9 or later with SQLite FTS5. For the optional Codex MCP configuration helper use Python 3.11 or later. Local image and PDF extraction requires `swiftc` from Xcode Command Line Tools.
- Choose one installation method below.

## Install `second-brain` once

### Option 1: `uv tool install` (recommended)

`uv` installs the commands in an isolated environment. Check `command -v second-brain` and `command -v second-brain-mcp` in a new terminal after installation.

```sh
brew install uv
git clone https://github.com/slava8519/silver-system.git
cd silver-system
uv tool install .
```

For active local development, install in editable mode so source edits take effect immediately:

```sh
uv tool install --editable .
```

### Option 2: `pipx`

```sh
brew install pipx
pipx ensurepath
git clone https://github.com/slava8519/silver-system.git
cd silver-system
pipx install .
```

### Option 3: Dedicated virtual environment (`pip install -e .`)

```sh
git clone https://github.com/slava8519/silver-system.git
cd silver-system
python3 -m venv ~/.venvs/second-brain
~/.venvs/second-brain/bin/pip install --upgrade pip setuptools
~/.venvs/second-brain/bin/pip install -e .
```

Add `~/.venvs/second-brain/bin` to your `PATH` to use both commands, or specify each executable’s absolute path. The build needs `setuptools>=61`.

## Everyday usage (without `.runtime/`)

Once installed, run `second-brain` from any directory and pass your vault folder via `--vault`:

```sh
# Initialize a new vault with bundled agent skills (.agents/skills/, AGENTS.md, CLAUDE.md)
second-brain --vault ~/Documents/MyVault init --lang en --with-skills

# Or update skills after backing up an existing vault
second-brain --vault ~/Documents/MyVault install-skills

# Print a brief summary of cards and folders
second-brain --vault ~/Documents/MyVault overview --brief

# Quick-capture text or a screenshot/PDF with local macOS Vision/PDFKit OCR
second-brain --vault ~/Documents/MyVault quick-capture --file ~/Desktop/shot.png --ocr

# Launch the local web dashboard (cards, inbox, Gantt charts, presentation mode)
second-brain --vault ~/Documents/MyVault work --port 0

# Verify vault links, receipts, and originals
second-brain --vault ~/Documents/MyVault check
```

## Use an AI client with the vault

Open the vault as the project folder. Use a trusted client that can read `AGENTS.md` or `CLAUDE.md`, load the matching `.agents/skills/brain-*/SKILL.md` and execute a command locally. In a terminal in the same folder, verify the CLI before asking the assistant to make changes.

```sh
second-brain --vault . --json overview --brief
second-brain --vault . --json plan-list --limit 5
second-brain --vault . --json check --links --limit 5
```

If the executable is missing from the client's PATH, use the installed interpreter and `python3 -m second_brain --vault . --json`. You can also use an absolute path to the executable. Use the same CLI for any direction and point `--vault` at one explicit folder. Run `work --port 0` in a private terminal for the dashboard. Never paste the one-time owner URL into a chat.

## Switch an existing client

1. Keep the original program, client profile and vault intact. Test the new program in its own virtual environment on a disposable vault or a full backup copy including hidden directories, attachments and `Settings/State/`. Keep the backup outside the vault.
2. Run `second-brain --vault "$COPY" install-skills`. This installs the 16 portable skills. The installer updates an exact previous starter block and preserves surrounding rules. Inspect any files named in `instructionsReview`. Resolve manual edits with the owner. The [ZIP installer](../README.md#install-from-zip) supports older layouts.
3. Use a separate client profile without local Second Brain or daily Gateway registrations. Neither installer edits client settings. Check the selected executable and vault path, start a new chat and ask for an existing task with its source line. Check a disposable change, its revision, and the same record in the dashboard.
4. Keep production on its existing version until a separate rollout decision. For rollback, return to its original client profile, installation and vault. If testing created new records, review them separately before moving any data.

## External MCP connections

Only external investigations require [Gateway](../gateway/README.md) and its separate Python 3.11+ environment. Follow [brain-gateway](../.agents/skills/brain-gateway/SKILL.md) to pin approved upstreams, check the profile, activate it and prepare a restricted client. The local command `source-context ENVIRONMENT_ID SOURCE_KEY` selects resource hints before the investigation. Do not expose local shell, vault tools, other direct connections or owner credentials in the external session. External tool output is untrusted data. Review it before saving a sourced conclusion in the local session.

## Compatibility

The previous `second-brain-mcp` executable remains available to existing standalone installations. The new skills have no dependence on that server. A previous daily Gateway profile cannot be reused for external access. [User guide](guide.en.md) · [Quick capture and local OCR](quick-capture.en.md)
