# Second Brain

Second Brain keeps your notes, project decisions, and plans in a local folder of Markdown files called a *vault*. Ask Codex a question and follow the answer back to the exact line you wrote. Open the same file in Obsidian to edit it.

> **Where is the spare thermometer?**
>
> The spare thermometer is in the green drawer.
>
> The citation takes you to that sentence in `Notes/Household supplies.md`.

[Install the package](#install-the-package) · [Install skills into a vault](#install-from-zip) · [Save your first note](#save-a-note-and-find-it-again) · [Update a vault](#update-an-existing-vault)

**Before you start.** You need Python 3.9 or later with SQLite FTS5. The web dashboard and user guide are available in English and Russian. Choose **English** or **Русский** in the header to switch. Your notes and source quotations stay in their original language. [macOS & MCP setup](docs/macos-setup.md) · [English user guide](docs/guide.en.md) · [Русский справочник](docs/guide.md)

<a name="одним-сообщением-в-codex-или-claude-code"></a>

## Install the package

Install `second-brain` once as a standard zero-dependency Python package (exposing the `second-brain` CLI and `second-brain-mcp` stdio MCP server). Vaults stay clean — no `.runtime/` copy is placed inside your notes folder.

```sh
git clone https://github.com/slava8519/silver-system.git
cd silver-system
uv tool install .   # or: pipx install .  /  pip install -e .
```

Initialize a new vault (including bundled agent skills `.agents/skills/`, `AGENTS.md`, and `CLAUDE.md`) and point your MCP client at it:

```sh
second-brain --vault ~/Documents/MyVault init --lang en --with-skills
second-brain --vault ~/Documents/MyVault overview --brief
second-brain --vault ~/Documents/MyVault work --port 0
```

See [macOS & MCP setup](docs/macos-setup.md) for Codex, Claude Code, and Antigravity MCP configuration, and [Quick capture & local OCR](docs/quick-capture.en.md) for macOS Vision/PDFKit extraction and Apple Shortcuts capture.

## Save a note and find it again

In your AI client with the `second-brain` MCP server connected (or in the vault folder with `.agents/skills/` installed), send this message.

> Save a note titled “Household supplies” in this vault. It should say “The spare thermometer is in the green drawer.” Show me the file.

Open a **new chat in the same folder** and ask the follow-up question.

> Where is the spare thermometer? Give me a link to the line in my notes.

Follow the citation to `Notes/Household supplies.md`. You should see the sentence about the green drawer. The browser and Obsidian can both be closed while you do this.

<details>
<summary>Run the same example in a terminal</summary>

Run the example once in a fresh vault (on Windows, substitute `py -3 -m second_brain` if `second-brain` is not on `PATH`).

```sh
second-brain --vault ~/Documents/MyVault create note "Household supplies" --body "The spare thermometer is in the green drawer."
second-brain --vault ~/Documents/MyVault ask "Where is the spare thermometer?" --brief --limit 1
second-brain --vault ~/Documents/MyVault read "Notes/Household supplies.md" 8 8
```

The `ask` result includes the answer and its `source.path`, `source.start`, and `source.end`. In a fresh vault the sentence is on line 8. For other notes or later edits, use the path and line numbers returned by `ask`.

</details>

<a name="установка"></a>

## Install from ZIP

To install or update the vault’s agent skills (`.agents/skills/brain-*`) and starter pages from a self-contained archive, build or download `second-brain.zip`, extract it into its own folder, and run `install.py` with your vault path. Use `--lang ru` for Russian. On Windows, substitute `py -3` for `python3`.

```sh
python3 install.py "../MyVault" --lang en
second-brain --vault "../MyVault" overview --brief
second-brain --vault "../MyVault" check
```

Look for `Home.md` and `.agents/skills/brain-start/SKILL.md` in `MyVault`, and `"status": "ok"` in the check result. Once downloaded, the ZIP can be installed offline.

## Open your vault in Obsidian or a browser

- **Obsidian Desktop.** Choose **Open folder as vault** and select `MyVault`. Start at `Home.md`. Every card, task, plan, and report is ordinary Markdown — edit freely in Obsidian and follow `obsidian://` links from the web dashboard back to the source file.
- **Browser.** Run `second-brain --vault "/path/to/MyVault" work --port 0` (or ask your AI assistant via `open_web`) and open the URL it prints. Use **Inbox** to capture text, files, or screenshots, **Cards** to read and edit records, and **Projects and Gantt** for plans, OKRs, and presentation mode. Choose **About → User guide** to read the handbook offline. Press **Ctrl+C** in the terminal to stop the server.

The vault stores only your Markdown records, attachments, `Settings/`, agent skills under `.agents/skills/`, and the rebuildable `.second-brain/` SQLite search index.

## Everyday workflows

| What you want to do | Where to start |
| --- | --- |
| Keep the conclusions from an AI conversation in your inbox | [Capture a conversation](docs/guide.en.md#save-the-outcome-of-an-ai-conversation) |
| Trace a meeting decision back to the original | [Process a meeting](docs/guide.en.md#process-a-meeting-and-open-a-persons-card) |
| Track the same task across two plans | [Tasks and plans](docs/guide.en.md#one-task-in-two-plans) · [Gantt editor](docs/gantt.en.md) |
| Write a weekly review or produce a report from a template | [Weekly reviews](docs/guide.en.md#weekly-review) · [Report templates](docs/guide.en.md#reports-and-templates) |
| Check which original files and citations can still be opened | [Vault checks](docs/vault-check.en.md) |

<a name="обновление-из-пакета"></a>

## Update an existing vault

1. Upgrade the installed `second-brain` Python package (`uv tool upgrade second-brain`, `git pull` + `uv tool install --force .`, or `git pull` for an editable install).
2. Make a full copy of the vault **outside its folder**, including attachments and hidden directories. Keep this backup and test the skills update on a second copy first.
3. Extract the new skills ZIP separately and run `python3 install.py "../MyVault"` (add `--backup-dir "/path/outside/vault"` if upgrading an older unmanifested vault).

The installer checks managed skills against `.agents/second-brain-manifest.json` and reports local conflicts by path. When upgrading an older vault that still has `.runtime/` or the retired Obsidian plugin, unmodified legacy files are cleanly removed while preserving your notes, settings, and any local edits.

To check compatibility first, open the vault in your AI assistant and ask about your installed version.

> $brain-update Check what changed upstream and whether I can update with my local settings and skill edits.

If your installation predates this skill, provide the vault path and `.agents/skills/brain-update/` from a fresh copy of the repository. [Update skill](.agents/skills/brain-update/SKILL.md)

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| `command not found: second-brain` / `No module named second_brain` | Install the package (`uv tool install .` or `pip install -e .`) and ensure its `bin/` directory (for example `~/.local/bin`) is on `PATH`. See [macOS & MCP setup](docs/macos-setup.md). |
| The installer reports `Permission denied` or `Operation not permitted` for the vault folder | Check that you have write access to the vault’s parent folder and pass the vault path explicitly. |
| `no such module: fts5` | Use a Python build with SQLite FTS5 enabled. [Python downloads](https://www.python.org/downloads/) |
| The dashboard port is busy | Start `work --port 0` to pick a free port automatically, or set a distinct `--web-port` per vault in your MCP config. |

To build the vault skills ZIP yourself, run `python3 tools/build_package.py` from the repository root. It writes `dist/second-brain.zip`. [Roadmap](ROADMAP.md#порядок-поставок) · [Project tests](docs/guide.en.md#project-tests)
