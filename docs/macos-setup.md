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

For a single client entry, [brain-gateway](../.agents/skills/brain-gateway/SKILL.md) can configure the vault for daily work and prepare a separate read-only investigation session.

The Python package includes 16 skills. Use `init --with-skills` for a new vault or `install-skills` for an existing vault. Review any conflicts with local edits before retrying. For an older vault with `.runtime/` see the [ZIP installer](../README.md#install-from-zip). Preserve the whole vault, including `Settings/State/` and attachments, when backing up. You can rebuild the search index in `.second-brain/search.sqlite3`. [User guide](guide.en.md) · [Quick capture and local OCR](quick-capture.en.md)

## MCP configuration

### One Gateway for the vault

Use the same trusted source revision for the core package and Gateway. Keep the standalone core installation for CLI and independent web access. Gateway has its own environment and requires Python 3.11 or later.

1. **Check the installation.** From the same checkout run `uv tool install --python 3.13 --with "$PWD" ./gateway`. Set `CORE_PYTHON` to the absolute path of the trusted Python interpreter in the separate core installation. Run `second-brain-gateway doctor --core-python "$CORE_PYTHON"` and check for `peer=match`. A plain `doctor` call reports only the Gateway installation. For a rehearsal use separate installations, a copied vault, private state and an isolated client home. Redirect copied settings before starting a client.
2. **Preview.** Set `VAULT` to the absolute path of the selected vault and `PROJECT` to the trusted client project root. Use a private project for machine-specific configuration. Review user, project and plugin connections separately. Keep the lock and generated changes outside the vault and source control. The local profile needs no tokens or environment card.

```sh
PRIVATE="$(mktemp -d)"
EDITOR_SCRIPT="$VAULT/.agents/skills/brain-environment/scripts/environment.py"
python3 -IB "$EDITOR_SCRIPT" --client codex --project "$PROJECT" list
second-brain-gateway status --vault "$VAULT"
second-brain-gateway prepare --vault "$VAULT" --out "$PRIVATE/local.lock" --lang en --web-port 0 --core-python "$CORE_PYTHON"
```

3. **Apply the reviewed profile and preview the client change.** Set `REV` to the reviewed lock revision. When replacing an existing profile, also pass `--previous "$OLD"` to `activate` with the current `active` revision. Keep a copy of the old lock. For a custom state directory use the same `SECOND_BRAIN_GATEWAY_HOME` throughout.

```sh
second-brain-gateway activate --vault "$VAULT" --lock "$PRIVATE/local.lock" --revision "$REV"
second-brain-gateway client --environment daily --revision "$REV" --out "$PRIVATE/change.json"
python3 -IB "$EDITOR_SCRIPT" --client codex --project "$PROJECT" switch "$PRIVATE/change.json" --vault "$VAULT"
```

   The last command prepares one change to one file. It registers Gateway and disables the direct `second-brain` definition if present. For the Codex example below append `--direct second_brain`. Check the selected file, profile, disabled routes, launch command and local rules in `AGENTS.md` and `CLAUDE.md`. Repeat the same `switch` command with `--plan "$PLAN"` from the preview to apply. Keep the returned `receipt` privately. For [other clients and scopes](../.agents/skills/brain-environment/references/clients.md), use `--client claude` or `--client antigravity` and choose either `--project "$PROJECT"` or `--user`. For Claude Code this removes the direct definition from the selected file. Keep private paths out of shared `.mcp.json` files. For a personal setting within a shared project, use Claude Code's native controls.

4. **Verify in a new session.** Check the loaded skills and tools, including client-specific prefixes. Look for one active `second-brain-gateway` route to this vault. Ask it to read a line and open the dashboard. Use an authorized sample on the copy to verify writing and reading after a restart. In a separate investigation session use only the permitted source and ID. Never switch to a direct server or shell after a Gateway refusal.
5. **Roll back.** Stop the affected sessions. Preview `python3 -IB "$EDITOR_SCRIPT" --client codex --project "$PROJECT" rollback "$RECEIPT"`, then repeat with `--plan "$UNDO_PLAN"` after review. Undo separate files in reverse order. To restore a previous lock, reactivate its saved file with `--revision "$OLD" --previous "$REV"`. On first installation, closing the session and removing the client route suffices. Verify the direct connection and the new records. Preserve the journal and any subsequent manual edits.

### Direct MCP installation

For standalone deployments without Gateway, Second Brain ships a zero-dependency stdio MCP server with 23 typed tools. For [personalization](guide.en.md#personalization-and-feedback), `personalization_read` selects owner settings and `personalization_manage` submits proposals. Upgrade the core and Gateway together and preview and activate the updated daily profile before restarting a client previously configured for 21 tools. The `open_web` tool opens an editable dashboard, so treat it as privileged. For any mixed read/write tool check its action and arguments before calling it.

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
- `--web-port 8777` requests port 8777 when starting a dashboard. If the port is busy, the server picks a free one. The default `--web-port 0` picks a free port from the start.

Chats using the same vault and active Gateway profile share one dashboard. When another chat calls `open_web`, it gets `reused=true` and the existing server address, even with `--web-port 0` or a fallback port. The browser may still open a new tab. Standalone MCP, Gateway and the CLI `work` command use separate servers.

Use `open_web(open_browser=true)` for Gateway edits, approvals and private views. A one-time link goes directly to the system browser. When launching with `work`, open the private terminal link within ten minutes. Keep it out of chat and shared logs.

For direct MCP imports, set `SECOND_BRAIN_IMPORT_DIR` in the server environment to the absolute path of a dedicated folder outside your vault. Only put files there if the assistant may read them. Without that setting, you can still upload files in the browser. Gateway asks you to review each import request.

Only the session that started the server can restart it with `open_web(restart=true)`. When that session ends, the server stops. The next `open_web` call starts a new one.

## How MCP and skills work together

Ask [brain-environment](../.agents/skills/brain-environment/SKILL.md) to create or edit an environment and plan any client changes. Check whether the project or user settings apply. The assistant can compare tool schemas and verify an authorized read. [Client scope, backup and rollback](../.agents/skills/brain-environment/references/clients.md) · [Environments in the dashboard](guide.en.md#environments-in-the-dashboard)

- The MCP server (`second-brain mcp`) exposes tools for the vault specified by `--vault`. With Gateway, external sources require approved read policies and access checks.
- **Vault-local `AGENTS.md` and `.agents/skills/`** live in the vault folder and hold the behavioral rules: exact line-level source citations, personal vs. shared fact boundaries, revision conflict checks, owner confirmation before destructive changes, and multi-step workflows (Inbox triage, Gantt scheduling, OKRs, editorial report review).

Enable the skills folder in your client or point it to the relevant `SKILL.md`. Ask `brain-analyze` to compare sources. A request to save the findings uses `brain-record` in a write-enabled session. In a read-only investigation, stay within the approved profile.
