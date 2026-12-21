---
type: doc
schema_version: 1
updated: 2026-12-21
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

## Scheduled jobs with launchd

`second-brain` does **not** include a built-in background daemon and does **not** automatically install, enable, or modify `launchd` jobs during installation or package upgrades. Any recurring schedule is configured and owned explicitly by you through macOS `launchd` (`~/Library/LaunchAgents/`).

Supported `schedule-run --job` values:
- `health-check` — runs `check --snapshot new`, saving only the local check snapshot and a safe status summary (exits `1` when `issues` or `incomplete` are found).
- `weekly-review` — prepares a `weekly-review` draft of the configured closed plan in `owner_review` mode and waits for your approval in the local web dashboard (`owner_review_required`).
- `nightly-inbox` — prepares `inbox_batch` drafts in `owner_review` mode. By default (`egress` `local_only`), it runs deterministically offline with **0 bytes** sent to external LLMs (registers arrivals, deduplicates by SHA-256, and surfaces unprocessed items in **Needs attention**); external LLM use requires an explicit owner opt-in in vault settings.

Rules for safe `launchd` configuration:
- Pass **absolute paths** for both the `second-brain` executable (for example from `command -v second-brain`) and your vault directory — never rely on `~`, `$VAR`, or shell wrapper scripts (`sh -c`).
- Pass each flag and argument as a **separate** `<string>` entry in `ProgramArguments`.
- Point `StandardOutPath` and `StandardErrorPath` to a private user-owned log directory (such as `~/Library/Logs/SecondBrain/`). `schedule-run` writes only a safe JSON summary without card bodies, quotes, or personal details.
- Test manually with `--dry-run` before loading the agent (`--dry-run` creates no reservations, snapshots, or drafts).

Example `~/Library/LaunchAgents/com.secondbrain.health-check.plist` (replace `/Users/YOUR_USER/...` with your actual absolute paths, and swap `health-check` for `weekly-review` or `nightly-inbox` in separate agents as needed):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.secondbrain.health-check</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/YOUR_USER/.local/bin/second-brain</string>
    <string>--vault</string>
    <string>/Users/YOUR_USER/Documents/MyVault</string>
    <string>--json</string>
    <string>schedule-run</string>
    <string>--job</string>
    <string>health-check</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>3</integer>
    <key>Minute</key>
    <integer>15</integer>
  </dict>
  <key>StandardOutPath</key>
  <string>/Users/YOUR_USER/Library/Logs/SecondBrain/health-check.out.log</string>
  <key>StandardErrorPath</key>
  <string>/Users/YOUR_USER/Library/Logs/SecondBrain/health-check.err.log</string>
</dict>
</plist>
```

Verify and manage the agent manually in Terminal:

```sh
mkdir -p ~/Library/Logs/SecondBrain
/Users/YOUR_USER/.local/bin/second-brain --vault /Users/YOUR_USER/Documents/MyVault --json schedule-run --job health-check --dry-run
plutil -lint ~/Library/LaunchAgents/com.secondbrain.health-check.plist
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.secondbrain.health-check.plist
# To unload later:
launchctl bootout "gui/$(id -u)/com.secondbrain.health-check"
```

Scheduled runs never auto-commit drafts or bypass `owner_review_required`. Open the dashboard with `second-brain --vault /Users/YOUR_USER/Documents/MyVault work --port 0` to review and confirm prepared drafts.

## Compatibility

The previous `second-brain-mcp` executable remains available to existing standalone installations. The new skills have no dependence on that server. A previous daily Gateway profile cannot be reused for external access. [User guide](guide.en.md) · [Quick capture and local OCR](quick-capture.en.md)
