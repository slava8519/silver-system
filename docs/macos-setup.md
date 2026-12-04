---
type: doc
schema_version: 1
updated: 2026-12-03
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
# Initialize a new vault (or add Second Brain folders to an existing Markdown folder)
second-brain --vault ~/Documents/MyVault init --lang en

# Print a brief summary of cards and folders
second-brain --vault ~/Documents/MyVault overview --brief

# Launch the local web dashboard (cards, inbox, Gantt charts, presentation mode)
second-brain --vault ~/Documents/MyVault work --port 0

# Verify vault links, receipts, and originals
second-brain --vault ~/Documents/MyVault check
```

Your vault only stores your Markdown notes, attachments, `Settings/`, and the rebuildable `.second-brain/` SQLite search index — no `.runtime/` program copy is needed. For full workflow details, see the [User guide](guide.en.md) and [README](../README.md).

## MCP configuration

Second Brain ships a zero-dependency stdio MCP server exposing 15 focused tools (`vault_overview`, `vault_search`, `read_lines`, `record_get`, `record_write`, `record_lifecycle`, `inbox_manage`, `people_manage`, `project_updates`, `plan_gantt`, `task_manage`, `okr_manage`, `report_manage`, `vault_check`, and `open_web`).

Verify the entrypoint directly in your terminal (press `Ctrl+D` to exit):

```sh
second-brain --vault ~/Documents/MyVault mcp --lang en
```

Or use the dedicated `second-brain-mcp` console script (`second-brain-mcp --vault ~/Documents/MyVault --lang en`). Use the full path from `which second-brain` (for example `~/.local/bin/second-brain`) if a GUI client does not inherit your shell `PATH`.

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.second_brain]
command = "second-brain"
args = ["--vault", "/Users/YOUR_USER/Documents/MyVault", "mcp", "--lang", "en"]
```

### Claude Code (`~/.claude.json` or CLI)

Add via the CLI:

```sh
claude mcp add second-brain -- second-brain --vault /Users/YOUR_USER/Documents/MyVault mcp --lang en
```

Or add to `~/.claude.json`:

```json
{
  "mcpServers": {
    "second-brain": {
      "command": "second-brain",
      "args": ["--vault", "/Users/YOUR_USER/Documents/MyVault", "mcp", "--lang", "en"]
    }
  }
}
```

### Antigravity (`~/.gemini/antigravity/mcp_config.json`)

```json
{
  "mcpServers": {
    "second-brain": {
      "command": "second-brain",
      "args": ["--vault", "/Users/YOUR_USER/Documents/MyVault", "mcp", "--lang", "en"]
    }
  }
}
```

> Tip: Replace `--lang en` with `--lang ru` for Russian diagnostics and Web UI default language, and optionally pass `--web-port 8766` if you prefer a fixed local port when calling `open_web`.
