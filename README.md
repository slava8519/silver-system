# Second Brain

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-blue.svg)](pyproject.toml)
[![Zero runtime dependencies](https://img.shields.io/badge/Dependencies-Zero-brightgreen.svg)](pyproject.toml)

Second Brain is a local-first Markdown knowledge base and planning workspace. It keeps your notes, directions, projects, people, plans, OKRs, and reports in an ordinary folder of Markdown files called a *vault*. Ask an AI client (Codex, Claude Code, Antigravity, or a local LLM) a question and follow every claim back to the exact line you wrote. Open the same files in Obsidian or the built-in local web dashboard.

> **Where is the spare thermometer?**
>
> The spare thermometer is in the green drawer.
>
> The citation takes you to that sentence in `Notes/Household supplies.md`.

[Install the package](#install-the-package) · [Key capabilities](#key-capabilities) · [Install skills into a vault](#install-skills-into-a-vault) · [Save your first note](#save-a-note-and-find-it-again) · [Update a vault](#update-an-existing-vault) · [License](#license)

**Before you start.** You need Python 3.9 or later with SQLite FTS5. The dashboard and user guide are available in English and Russian. Switch languages with **EN** or **RU** in the dashboard header. On a phone, open the menu at the top left and scroll to the bottom. Your notes and source quotations stay in their original language. [macOS setup](docs/macos-setup.md) · [English user guide](docs/guide.en.md) · [Русский справочник](docs/guide.md)

## Key capabilities

- **Universal skills and CLI.** The assistant reads the matching skill in `.agents/skills/` and runs `second-brain --vault "$VAULT" --json` with the requested command. The CLI, dashboard and Obsidian share the same records. [Local workflows and migration notes (RU)](docs/direct-skills.md) · [Tested agent tasks (RU)](docs/agent-workflows.md)
- **Digital environments.** Use [Environments](docs/guide.en.md#environments-in-the-dashboard) or ask [brain-environment](.agents/skills/brain-environment/SKILL.md) to create and edit an environment. Link projects, group documents and describe how to match observations across sources. Open **Environments → Connections** to manage optional external sources. [Client configuration and rollback](.agents/skills/brain-environment/references/clients.md) cover Codex, Claude Code and Antigravity.
- **Source context.** Keep [resource hints](docs/guide.en.md#source-context) per environment and MCP source. A single source can cover multiple Grafana instances, dashboards, logs or repositories. [Starting policy](gateway/README.md#стартовая-политика) · [Calibration on Kubernetes](lab/analyst/CALIBRATION.md)
- **Cross-source analysis.** Compare notes directly, or prepare a question in an environment and review the prompt before pasting it into your AI client. [brain-analyze](.agents/skills/brain-analyze/SKILL.md) checks evidence in the selected scope. Save a separate analysis with source lines in the dashboard or through [brain-record](.agents/skills/brain-record/SKILL.md). Try [three local examples](docs/guide.en.md#digital-environments-and-the-analyst) or run the separate [Git, metrics and logs lab](lab/analyst/README.md).
- **Local-first, zero dependencies:** Pure Python stdlib + SQLite FTS5 (`search.sqlite3`) and plain Markdown files with machine state isolated in `Settings/State/*.json`.
- **Directions as live workspaces** use plain Markdown cards with a `## На столе` section for tracked items and manual Obsidian bullets, monthly rolling archives (`Archive/DirectionHistory/`), and one-step promotion to projects (`promote-to-project`).
- **Dual Gantt & OKR planning:** Formal plan/OKR Gantt (`#plan/<id>`) paired with an automatic virtual **Off-plan Projects Gantt** (`#offplan-gantt`) for spontaneous projects outside main OKR reporting, plus proactive suggestions to promote work to projects or attach extra initiatives to existing Key Results (`work-suggestions`).
- **[Glossary & Skills](docs/guide.en.md#skills--glossary).** Maintain scoped terms, aliases/ASR variants, definitions, and formatting rules (`outputForm`) as strictly reference data (`dataOnly: true`) across `project → direction → vault`, alongside owner-approved situational methodologies. Review suggestions in Inbox and verify integrity without reading files directly.
- **[Situational context skills](docs/guide.en.md#situational-skills).** Attach reusable Markdown methodologies (`Settings/Workflows/Context/`) with plain-language conditions to any of 16 vault targets (`vault`, areas, projects, tasks, notes, MCP sources, people, teams, plans, OKRs, Gantt groups, and reports). Two-step selection (`candidates` → `resolve`) loads only matched skills, while Inbox proposals and full lifecycle controls (`fork`, `pause`, `reconcile`, `forget`) require owner approval in the local dashboard, with zero runtime dependencies (`dependencies = []`).
- **Source checks.** Use `read`, `read-batch` and `verify-citations` to check original lines. Personal observations stay private by default. Access people through `person` and `owner-context`.
- **Focused reads.** Start with `overview --brief`, `show ID --brief` or `plan-summary`. Use filters, `--limit` and `--offset` to request the next page. [Reading a Gantt chart](docs/gantt.en.md#reading-a-plan-through-the-cli)
- **[Inbox history](docs/guide.en.md#add-material-to-inbox).** Cite a decision and its date separately, update linked work and summaries during review, and preview or undo corrections to previously processed material. Technical retries keep their own attribution. Use `period-events --start YYYY-MM-DD --end YYYY-MM-DD` to read grouped consequences and verify the source lines.
- **Adjustable Inbox review.** Start with 40 lines or request hundreds at a time for long transcripts. `inbox-prepare-chunk` fits source lines and short aliases into the requested byte budget. Follow a row’s `nextColumn` before using `nextStart`. Read the full row and give an explicit decision for a partial row. For [repeatable text capture](docs/quick-capture.en.md) supply a stable `--request-id`. [Window sizes and continuation](docs/guide.en.md#add-material-to-inbox)
- **macOS local OCR & quick capture:** Native Apple Vision + PDFKit text extraction for screenshots and PDFs with zero external Python packages.

<a name="одним-сообщением-в-codex-или-claude-code"></a>

## Install the package

Install `second-brain` once as a standard zero-dependency Python package. Vaults stay clean, with no `.runtime/` copy inside your notes folder. For a feature branch, install from its checkout.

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

[Gateway](gateway/README.md) is optional and serves only approved external MCP sources in a separate session. The local assistant needs access to a trusted CLI and the selected vault. [Setup on macOS](docs/macos-setup.md) · [Quick capture and local OCR](docs/quick-capture.en.md)

## Save a note and find it again

Open the vault folder in your AI client. Give the assistant access to the installed CLI and the skills under `.agents/skills/`. In a new chat, try this request.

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
```

The note receipt includes `revision` and `bodyMatches`. The search result includes the matching line and its `path`, `start` and `end`. Use these coordinates for the citation. If `truncatedFields` includes `text` or the sentence needs context, use `read PATH START END` with the returned location.

</details>

<a name="установка"></a>

## Install from ZIP

The [skills ZIP](dist/second-brain.zip) contains the installer, skills and starter pages. Install the [Python package](#install-the-package) separately for the CLI and dashboard. Extract the archive into its own folder, open a terminal there and run the following commands. Use `--lang ru` for Russian. On Windows, substitute `py -3` for `python3`.

```sh
python3 install.py "../MyVault" --lang en
second-brain --vault "../MyVault" overview --brief
second-brain --vault "../MyVault" check
```

Look for `Home.md` and `.agents/skills/brain-start/SKILL.md` in `MyVault`, and `"status": "ok"` in the check result. Once downloaded, the ZIP can be installed offline.

## Open your vault in Obsidian or a browser

- **Obsidian Desktop.** Choose **Open folder as vault** and select `MyVault`. Start at `Home.md`. Every card, task, plan, and report is ordinary Markdown — edit freely in Obsidian and follow `obsidian://` links from the web dashboard back to the source file.
- **File imports.** Choose the exact file for `quick-capture --file` or [upload it through Inbox](docs/quick-capture.en.md). Only import material you intend to keep in this vault.
- **Browser.** Run `second-brain --vault "/path/to/MyVault" work --port 0` and open the one-time link in the terminal. Keep the link private. An assistant can launch `work --port 0 --open-browser` to keep this link out of chat. The browser receives owner access for settings, external connections and personal observations. Press **Ctrl+C** in that terminal to stop the server.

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
4. Review files listed in `instructionsReview` for old routing instructions. An unchanged previous starter block is updated in place. Custom edits are preserved. Run `second-brain --vault "/path/to/MyVault" check --links`, reopen the dashboard and start a fresh chat. Verify the copy before any rollout. [Switch an existing client](docs/macos-setup.md#switch-an-existing-client)

For a legacy vault containing `.runtime/` or the retired Obsidian plugin, use the [ZIP installer](#install-from-zip) in step 3. It removes unchanged legacy files. If prompted, pass `--backup-dir "/path/outside/vault"` to save files being replaced.

To check compatibility first, open the vault in your AI assistant and ask about your installed version.

> $brain-update Check what changed upstream and whether I can update with my local settings and skill edits.

If your installation predates this skill, provide the vault path and `.agents/skills/brain-update/` from a fresh copy of the repository. [Update skill](.agents/skills/brain-update/SKILL.md)

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| `command not found: second-brain` / `No module named second_brain` | Install the package (`uv tool install .` or `pip install -e .`) and ensure its `bin/` directory (for example `~/.local/bin`) is on `PATH`. See [macOS setup](docs/macos-setup.md). |
| The installer reports `Permission denied` or `Operation not permitted` for the vault folder | Check that you have write access to the vault’s parent folder and pass the vault path explicitly. |
| `no such module: fts5` | Use a Python build with SQLite FTS5 enabled. [Python downloads](https://www.python.org/downloads/) |
| The dashboard port is busy | Start `work --port 0` to pick a free port automatically. |

To build the vault skills ZIP yourself, run `python3 tools/build_package.py` from the repository root. It writes `dist/second-brain.zip`. [Roadmap](ROADMAP.md#порядок-поставок) · [Project tests](docs/guide.en.md#project-tests)

## Contributing & Security

- Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) for architecture rules, synthetic test conventions, and the pull request checklist.
- For security model details and private vulnerability reporting, see [SECURITY.md](SECURITY.md).

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 slava8519.
