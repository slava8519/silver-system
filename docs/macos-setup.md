---
type: doc
schema_version: 1
updated: 2026-12-12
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

For a managed research session, [brain-gateway](../.agents/skills/brain-gateway/SKILL.md) sets up one proxy entry. Remove direct routes to protected tools from that session after checking their scope. The optional Gateway is installed separately.

The Python package includes 15 skills. Use `init --with-skills` for a new vault or `install-skills` for an existing vault. Review any conflicts with local edits before retrying. For an older vault with `.runtime/` see the [ZIP installer](../README.md#install-from-zip). Preserve the whole vault, including `Settings/State/` and attachments, when backing up. You can rebuild the search index in `.second-brain/search.sqlite3`. [User guide](guide.en.md) · [Quick capture and local OCR](quick-capture.en.md)

## MCP configuration

Second Brain ships a zero-dependency stdio MCP server exposing 21 typed tools: read-only tools with `readOnlyHint: true` (`vault_overview`, `vault_search`, `read_lines`, `record_get`, `inbox_read`, `people_read`, `plan_read`, `okr_read`, `report_read`, `vault_inspect`, `open_web`) plus explicit write/manage tools (`record_write`, `record_lifecycle`, `inbox_manage`, `people_manage`, `project_updates`, `plan_gantt`, `task_manage`, `okr_manage`, `report_manage`, `vault_check`).

Verify the entrypoint directly in your terminal (press `Ctrl+D` to exit):

```sh
second-brain --vault ~/Documents/MyVault mcp --lang en
```

You can also run `second-brain-mcp --vault ~/Documents/MyVault --lang en`. If a GUI client does not inherit your shell `PATH`, replace `second-brain` in the examples with the absolute path from `command -v second-brain`. Replace `/Users/YOUR_USER/Documents/MyVault` with the absolute path to the chosen vault. Use one client entry per vault and give each entry a distinct name.

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.second_brain]
command = "second-brain"
args = ["--vault", "/Users/YOUR_USER/Documents/MyVault", "mcp", "--lang", "en", "--web-port", "8777"]
```

### Claude Code (`~/.claude.json` or CLI)

Add via the CLI:

```sh
claude mcp add second-brain -- second-brain --vault /Users/YOUR_USER/Documents/MyVault mcp --lang en --web-port 8777
```

Or add to `~/.claude.json`:

```json
{
  "mcpServers": {
    "second-brain": {
      "command": "second-brain",
      "args": ["--vault", "/Users/YOUR_USER/Documents/MyVault", "mcp", "--lang", "en", "--web-port", "8777"]
    }
  }
}
```

### Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "second-brain": {
      "command": "second-brain",
      "args": ["--vault", "/Users/YOUR_USER/Documents/MyVault", "mcp", "--lang", "en", "--web-port", "8777"]
    }
  }
}
```

### Options (`--lang` and `--web-port`)

- `--lang en` / `--lang ru`: Sets the default language for MCP error diagnostics and the Web UI launched by `open_web` (defaults to the vault's `Settings/interface-language.txt`, or `ru` when unset).
- `--web-port 8777` (default `0`): Fixes the local HTTP port used when `open_web` starts the background Web UI server, giving you stable bookmarkable URLs like `http://127.0.0.1:8777/#plan/...?present=1` across restarts. Omit `--web-port` (or keep `0`) to pick a free ephemeral port automatically, or assign a distinct port per vault if you run multiple vaults simultaneously.

## How MCP and skills work together

Ask [brain-environment](../.agents/skills/brain-environment/SKILL.md) to create or edit an environment and plan any client changes. Check whether the project or user settings apply. The assistant can compare tool schemas and verify an authorized read. [Client scope, backup and rollback](../.agents/skills/brain-environment/references/clients.md) · [Environments in the dashboard](guide.en.md#environments-in-the-dashboard)

- The MCP server (`second-brain mcp`) exposes tools for the vault specified by `--vault`. External sources need their own client connections and access checks.
- **Vault-local `AGENTS.md` and `.agents/skills/`** live in the vault folder and hold the behavioral rules: exact line-level source citations, personal vs. shared fact boundaries, revision conflict checks, owner confirmation before destructive changes, and multi-step workflows (Inbox triage, Gantt scheduling, OKRs, editorial report review).

Enable the skills folder in your client or point it to the relevant `SKILL.md`. Ask `brain-analyze` to compare sources. A request to save the findings uses `brain-record` in a write-enabled session. In a read-only investigation, stay within the approved profile.
