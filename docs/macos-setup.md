---
type: doc
schema_version: 1
updated: 2026-12-04
status: active
---

# macOS Setup Guide

Install `second-brain` once on your Mac and point it at any vault folder with `--vault`. You do not need to copy `.runtime/` into your vaults.

## Prerequisites

- macOS with **Python 3.9 or later** and SQLite FTS5 enabled (macOS Xcode Command Line Tools `/usr/bin/python3`, Homebrew Python, or `uv`-managed Python all include FTS5).
- Choose one installation method below.

## Install `second-brain` once

### Option 1: `uv tool install` (recommended)

`uv` installs `second-brain` in an isolated environment and puts the `second-brain` command on your `PATH`.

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

Add `~/.venvs/second-brain/bin` to your `PATH` (or symlink `~/.venvs/second-brain/bin/second-brain` into `~/.local/bin`). Upgrading `pip` and `setuptools` before `pip install -e .` is required if you create the venv with Apple's built-in Python 3.9 (which ships `setuptools 58`).

## Everyday usage (without `.runtime/`)

Once installed, run `second-brain` from any directory and pass your vault folder via `--vault`:

```sh
# Initialize a new vault with bundled agent skills (.agents/skills/, AGENTS.md, CLAUDE.md)
second-brain --vault ~/Documents/MyVault init --lang en --with-skills

# Or update skills later in an existing vault without a separate ZIP
second-brain --vault ~/Documents/MyVault install-skills --lang en

# Print a brief summary of cards and folders
second-brain --vault ~/Documents/MyVault overview --brief

# Quick-capture text or a screenshot/PDF with local macOS Vision/PDFKit OCR
second-brain --vault ~/Documents/MyVault quick-capture --file ~/Desktop/shot.png --ocr

# Launch the local web dashboard (cards, inbox, Gantt charts, presentation mode)
second-brain --vault ~/Documents/MyVault work --port 0

# Verify vault links, receipts, and originals
second-brain --vault ~/Documents/MyVault check
```

Your vault only stores your Markdown notes, attachments, `Settings/`, `.agents/skills/`, and the rebuildable `.second-brain/search.sqlite3` unified FTS5 search index — no `.runtime/` program copy is needed. For full workflow details, see the [User guide](guide.en.md), [Quick capture & local OCR](quick-capture.en.md), and [README](../README.md).

## MCP configuration

Second Brain ships a zero-dependency stdio MCP server exposing 21 typed tools: read-only tools with `readOnlyHint: true` (`vault_overview`, `vault_search`, `read_lines`, `record_get`, `inbox_read`, `people_read`, `plan_read`, `okr_read`, `report_read`, `vault_inspect`, `open_web`) plus explicit write/manage tools (`record_write`, `record_lifecycle`, `inbox_manage`, `people_manage`, `project_updates`, `plan_gantt`, `task_manage`, `okr_manage`, `report_manage`, `vault_check`).

Verify the entrypoint directly in your terminal (press `Ctrl+D` to exit):

```sh
second-brain --vault ~/Documents/MyVault mcp --lang en
```

Or use the dedicated `second-brain-mcp` console script (`second-brain-mcp --vault ~/Documents/MyVault --lang en`). Use the full path from `which second-brain` (for example `~/.local/bin/second-brain`) if a GUI client does not inherit your shell `PATH`.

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

After connecting Second Brain, ask [brain-environment](../.agents/skills/brain-environment/SKILL.md) to manage other MCP sources. Specify the client and project. The assistant can preview a change, apply it, compare tool schemas and check an authorized read. [Client scope, backup and rollback](../.agents/skills/brain-environment/references/clients.md)

- **Global MCP server (`second-brain mcp`)** is configured once in your AI client and provides the typed, schema-validated tools bound to your vault path (`--vault ...`). Your vault stays clean without a `.runtime/` program copy.
- **Vault-local `AGENTS.md` and `.agents/skills/`** live in the vault folder and hold the behavioral rules: exact line-level source citations, personal vs. shared fact boundaries, revision conflict checks, owner confirmation before destructive changes, and multi-step workflows (Inbox triage, Gantt scheduling, OKRs, editorial report review).

When you open your vault in Codex, Claude Code, or Antigravity, the assistant reads the relevant `SKILL.md` for *how to reason and verify*, and calls the `second-brain` MCP tools directly to read and update records (falling back to the `second-brain` CLI only when MCP is unavailable).
