# Second Brain

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-blue.svg)](pyproject.toml)
[![Zero runtime dependencies](https://img.shields.io/badge/Dependencies-Zero-brightgreen.svg)](pyproject.toml)

Second Brain is a local-first Markdown knowledge base, planning workspace, and MCP server (`second-brain-mcp`). It keeps your notes, directions, projects, people, plans, OKRs, and reports in an ordinary folder of Markdown files called a *vault*. Ask an AI client (Codex, Claude Code, Antigravity, or a local LLM) a question and follow every claim back to the exact line you wrote. Open the same files in Obsidian or the built-in local web dashboard.

> **Where is the spare thermometer?**
>
> The spare thermometer is in the green drawer.
>
> The citation takes you to that sentence in `Notes/Household supplies.md`.

[Install the package](#install-the-package) · [Key capabilities](#key-capabilities) · [Install skills into a vault](#install-skills-into-a-vault) · [Save your first note](#save-a-note-and-find-it-again) · [Update a vault](#update-an-existing-vault) · [License](#license)

**Before you start.** You need Python 3.9 or later with SQLite FTS5. The dashboard and user guide are available in English and Russian. Switch languages with **EN** or **RU** in the dashboard header. On a phone, open the menu at the top left and scroll to the bottom. Your notes and source quotations stay in their original language. [macOS & MCP setup](docs/macos-setup.md) · [English user guide](docs/guide.en.md) · [Русский справочник](docs/guide.md)

## Key capabilities

- **One Gateway for everyday work.** [Connect the vault](docs/macos-setup.md#one-gateway-for-the-vault) for local reads, writes and the dashboard. Start a separate restricted investigation to look up an approved source context and opt into external reads. [Gateway permissions and recovery](gateway/README.md) · [Client setup and rollback](.agents/skills/brain-environment/references/clients.md)
- **Digital environments.** Use [Environments](docs/guide.en.md#environments-in-the-dashboard) or ask [brain-environment](.agents/skills/brain-environment/SKILL.md) to create and edit an environment. Link projects, group documents and describe how to match observations across sources. Open **Environments → Connections** to manage optional external sources. [Client configuration and rollback](.agents/skills/brain-environment/references/clients.md) cover Codex, Claude Code and Antigravity.
- **Source context.** Keep [resource hints](docs/guide.en.md#source-context) per environment and MCP source. A single source can cover multiple Grafana instances, dashboards, logs or repositories. [Starting policy](gateway/README.md#стартовая-политика) · [Calibration on Kubernetes](lab/analyst/CALIBRATION.md)
- **Cross-source analysis.** Compare notes directly, or prepare a question in an environment and review the prompt before pasting it into your AI client. [brain-analyze](.agents/skills/brain-analyze/SKILL.md) checks evidence in the selected scope. Save a separate analysis with source lines in the dashboard or through [brain-record](.agents/skills/brain-record/SKILL.md). Try [three local examples](docs/guide.en.md#digital-environments-and-the-analyst) or run the separate [Git, metrics and logs lab](lab/analyst/README.md).
- **Local-first, zero dependencies:** Pure Python stdlib + SQLite FTS5 (`search.sqlite3`) and plain Markdown files with machine state isolated in `Settings/State/*.json`.
- **Directions as live workspaces** use plain Markdown cards with a `## На столе` section for tracked items and manual Obsidian bullets, monthly rolling archives (`Archive/DirectionHistory/`), and one-step promotion to projects (`promote_to_project`).
- **Dual Gantt & OKR planning:** Formal plan/OKR Gantt (`#plan/<id>`) paired with an automatic virtual **Off-plan Projects Gantt** (`#offplan-gantt`) for spontaneous projects outside main OKR reporting, plus proactive suggestions to promote work to projects or attach extra initiatives to existing Key Results (`work_suggestions`).
- **[Personalization and feedback](docs/guide.en.md#personalization-and-feedback).** Opt into a preferred level of detail, date order or retrospective structure for a vault, area or project. Review suggestions in Inbox, define local terms and reuse read-only workflows. Only the owner can approve changes in the dashboard.
- **23 MCP tools (`second-brain-mcp`):** Read and write tools, resources and prompts, private observations excluded by default (`personal=false`), and exact line-level citations. The server flags `inbox_read` and `open_web` as having side effects because they can create local sessions. Unknown top-level tool parameters are rejected.
- **MCP response size.** Direct MCP and daily Gateway return full fields by default (`compact=false`). For a local model with limited context, pass `compact=true` on tools that offer it. Explicit filters, page sizes, byte budgets and access rules still apply. [Reading a Gantt chart](docs/gantt.en.md#reading-a-plan-through-mcp)
- **[Inbox history](docs/guide.en.md#add-material-to-inbox).** Cite a decision and its date separately, update linked work and summaries during review, and preview or undo corrections to previously processed material. Technical retries keep their own attribution. Use `report_read(action="period_events", include_quotes=true)` to read grouped consequences with full source quotes in one response.
- **Adjustable Inbox review.** Start with 40 lines or request hundreds at a time for long transcripts. `inbox_read(action="prepare_chunk")` fits source lines and short aliases into the requested byte budget. Follow a row’s `nextColumn` before using `nextStart`. Read the full row and give an explicit decision for a partial row. For [repeatable text capture](docs/quick-capture.en.md) supply a stable `request_id`. [Window sizes and continuation](docs/guide.en.md#add-material-to-inbox)
- **macOS local OCR & quick capture:** Native Apple Vision + PDFKit text extraction for screenshots and PDFs with zero external Python packages.

<a name="одним-сообщением-в-codex-или-claude-code"></a>

## Install the package

Install `second-brain` once as a standard zero-dependency Python package (exposing the `second-brain` CLI and `second-brain-mcp` stdio MCP server). Vaults stay clean — no `.runtime/` copy is placed inside your notes folder.

```sh
git clone https://github.com/slava8519/silver-system.git
cd silver-system
uv tool install .   # or: pipx install .  /  pip install -e .
```

## Install skills into a vault

For a **new vault**, initialize the folder with all 16 bundled skills under `.agents/skills/`, plus `AGENTS.md` and `CLAUDE.md`. Use `--lang ru` for Russian starter pages.

```sh
second-brain --vault ~/Documents/MyVault init --lang en --with-skills
second-brain --vault ~/Documents/MyVault overview --brief
second-brain --vault ~/Documents/MyVault work --port 0
```

The last command starts the local dashboard. Open the printed address and press **Ctrl+C** in the terminal when done.

For an **existing vault**, follow the [backup and update steps](#update-an-existing-vault). You can install skills directly from the Python package or [use the ZIP](#install-from-zip).

For a single AI client entry install the [optional Gateway](docs/macos-setup.md#one-gateway-for-the-vault) from the same checkout with Python 3.11+. The [direct stdio server](docs/macos-setup.md#direct-mcp-installation) remains available for standalone installations. Editing Codex TOML with the environment skill requires Python 3.11 or later. See [Quick capture & local OCR](docs/quick-capture.en.md) for macOS Vision/PDFKit extraction and Apple Shortcuts capture.

## Save a note and find it again

In your AI client with the daily Gateway or direct MCP server connected (or in the vault folder with `.agents/skills/` installed), send this message.

> Save a note titled “Household supplies” in this vault. It should say “The spare thermometer is in the green drawer.” Show me the file.

Open a **new chat in the same folder** and ask the follow-up question.

> Where is the spare thermometer? Give me a link to the line in my notes.

Follow the citation to `Notes/Household supplies.md`. You should see the sentence about the green drawer. The browser and Obsidian can both be closed while you do this.

<details>
<summary>Run the same example in a terminal</summary>

Run the example once in a fresh vault (on Windows, substitute `py -3 -m second_brain` if `second-brain` is not on `PATH`).

```sh
second-brain --vault ~/Documents/MyVault create note "Household supplies" --body "The spare thermometer is in the green drawer."
second-brain --vault ~/Documents/MyVault search "spare thermometer" --brief --limit 1
second-brain --vault ~/Documents/MyVault read "Notes/Household supplies.md" 8 8
```

The `search` result includes the matching line and its `path`, `start`, and `end`. In a fresh vault the sentence is on line 8. For other notes or later edits, use the path and line numbers returned by `search`.

</details>

<a name="установка"></a>

## Install from ZIP

The [skills ZIP](dist/second-brain.zip) contains the installer, skills and starter pages. Install the [Python package](#install-the-package) separately for the CLI, MCP server and dashboard. Extract the archive into its own folder, open a terminal there and run the following commands. Use `--lang ru` for Russian. On Windows, substitute `py -3` for `python3`.

```sh
python3 install.py "../MyVault" --lang en
second-brain --vault "../MyVault" overview --brief
second-brain --vault "../MyVault" check
```

Look for `Home.md` and `.agents/skills/brain-start/SKILL.md` in `MyVault`, and `"status": "ok"` in the check result. Once downloaded, the ZIP can be installed offline.

## Open your vault in Obsidian or a browser

- **Obsidian Desktop.** Choose **Open folder as vault** and select `MyVault`. Start at `Home.md`. Every card, task, plan, and report is ordinary Markdown — edit freely in Obsidian and follow `obsidian://` links from the web dashboard back to the source file.
- **File imports.** Approve each file request in Gateway. For direct MCP, set `SECOND_BRAIN_IMPORT_DIR` to an absolute path to a dedicated folder outside the vault before starting the server. You can also [upload a file in Inbox](docs/quick-capture.en.md) or use the CLI without setting this variable.
- **Browser.** Run `second-brain --vault "/path/to/MyVault" work --port 0` and open the one-time link in the terminal, or ask your AI assistant to call `open_web(open_browser=true)`. The browser receives owner access for Gateway edits, confirmations, settings and personal observations. Keep the link private. The URL in an MCP reply provides ordinary navigation. Press **Ctrl+C** in the terminal to stop a server you started there.

Start in [Overview](docs/guide.en.md#open-a-working-vault). Use **Quick capture** to send text to Inbox, follow a deadline to its task, or select a count to browse the corresponding records. Press `Ctrl+K` or `⌘K` outside the editor to search for a card, a passage or a command.

Use the sidebar to open **Inbox** for files and screenshots, **Cards** to edit records, the [Relationship map](docs/guide.en.md#relationship-map) to trace a link to its source, or **Projects and Gantt** for plans and OKRs. Choose **About → User guide** for the offline handbook.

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

1. Stop active writers. Make a full copy of the vault **outside its folder**, including attachments and hidden directories. Keep this backup and test the update on a second copy first.
2. From the program checkout, run `git pull --ff-only`. For the installation shown above, run `uv tool install --force .` again. An editable installation picks up source changes from the checkout.
3. Run `second-brain --vault "/path/to/MyVault" install-skills`. The command checks managed files against `.agents/second-brain-manifest.json`. If it reports local edits, review the listed files before replacing them.
4. Run `second-brain --vault "/path/to/MyVault" check`. Review the result, restart the dashboard and reload the MCP server in your client. Repeat on the working vault once the copy passes.

For a legacy vault containing `.runtime/` or the retired Obsidian plugin, use the [ZIP installer](#install-from-zip) in step 3. It removes unchanged legacy files. If prompted, pass `--backup-dir "/path/outside/vault"` to save files being replaced.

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

## Contributing & Security

- Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) for architecture rules, synthetic test conventions, and the pull request checklist.
- For security model details and private vulnerability reporting, see [SECURITY.md](SECURITY.md).

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 slava8519.
