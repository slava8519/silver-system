# Second Brain

Second Brain keeps your notes, project decisions, and plans in a local folder of Markdown files called a *vault*. Ask Codex a question and follow the answer back to the exact line you wrote. Open the same file in Obsidian to edit it.

> **Where is the spare thermometer?**
>
> The spare thermometer is in the green drawer.
>
> The citation takes you to that sentence in `Notes/Household supplies.md`.

[Install with Codex or Claude Code](#install-with-codex-or-claude-code) · [Install from ZIP](#install-from-zip) · [Save your first note](#save-a-note-and-find-it-again) · [Preview the demo](#try-the-guided-demo) · [Update a vault](#update-an-existing-vault)

**Before you start.** You need Python 3.9 or later with SQLite FTS5. You can write notes and ask about them in English. The local browser interface, guided demo, and detailed guides are in Russian.

<a name="одним-сообщением-в-codex-или-claude-code"></a>

## Install with Codex or Claude Code

Open a folder such as `Notebooks` in Codex or Claude Code. The request below creates `Notebooks/MyVault`. To install in an **existing Obsidian vault**, open its parent folder and replace `MyVault` in the first line with the vault’s folder name. The installer needs write access to that parent folder. Paste the request into the chat.

```text
Install Second Brain in the MyVault folder inside the open folder from
https://github.com/slava8519/silver-system
Clone main into a temporary folder outside my vault. Record the commit
SHA. If already installed, follow “Update an existing vault” in that README.
Use python3 (py -3 on Windows). Extract dist/second-brain.zip into a
separate temporary folder. From there, run install.py with that Python
and the full path to that vault folder.
Run both commands from the installed vault’s .runtime folder.
python3 -m second_brain --vault .. overview --brief
python3 -m second_brain --vault .. work --port 0
Check that Home.md and .agents/skills/brain-start/SKILL.md exist
in the vault. Show me the local URL, the path to Home.md, and the SHA.
```

Open the **vault folder itself** for everyday use. Existing Markdown notes keep their format. Card search works with records in Second Brain format. If the dashboard closes with the chat session, [start it from Obsidian or a terminal](#open-your-vault-in-obsidian-or-a-browser).

## Save a note and find it again

In Codex, open the installed vault and send this message.

> Save a note titled “Household supplies” in this vault. It should say “The spare thermometer is in the green drawer.” Show me the file.

Open a **new chat in the same folder** and ask the follow-up question.

> Where is the spare thermometer? Give me a link to the line in my notes.

Follow the citation to `Notes/Household supplies.md`. You should see the sentence about the green drawer. The browser and Obsidian can both be closed while you do this.

<details>
<summary>Run the same example in a terminal</summary>

Open a terminal in the installed vault folder. Run the example once in a fresh vault. On Windows, use `py -3` for each Python command.

```sh
cd .runtime
python3 -m second_brain --vault .. create note "Household supplies" --body "The spare thermometer is in the green drawer."
python3 -m second_brain --vault .. ask "Where is the spare thermometer?" --brief --limit 1
python3 -m second_brain --vault .. read "Notes/Household supplies.md" 8 8
```

The `ask` result includes the answer and its `source.path`, `source.start`, and `source.end`. In a fresh vault the sentence is on line 8. For other notes or later edits, use the path and line numbers returned by `ask`.

</details>

<a name="установка"></a>

## Install from ZIP

[Download the vault installer ZIP](https://github.com/slava8519/silver-system/raw/refs/heads/main/dist/second-brain.zip). Extract it into its own folder and open a terminal there, next to `install.py`. The commands below create `MyVault` beside the extracted folder and check the installation. On Windows, substitute `py -3` for `python3`.

```sh
python3 install.py "../MyVault"
cd "../MyVault/.runtime"
python3 -m second_brain --vault .. overview --brief
python3 -m second_brain --vault .. check
```

Look for `Home.md` in `MyVault` and `"status": "ok"` in the check result. Open `MyVault` in Codex for the [first-note example](#save-a-note-and-find-it-again), or use its terminal instructions. Once downloaded, the ZIP can be installed offline.

## Try the guided demo

The demo shows the answer beside the exact line it came from. Here the travel checklist says the spare key is in the blue case.

![The demo answers a question about a spare key and highlights line 9 of the travel checklist.](docs/images/guided-demo-source.png)

To explore before adding your own notes, [download the installer ZIP](https://github.com/slava8519/silver-system/raw/refs/heads/main/dist/second-brain.zip) and extract it. From the folder containing `install.py`, run these commands to create a separate example vault. On Windows, use `py -3` for `python3`.

```sh
python3 install.py "../DemoVault" --demo
cd "../DemoVault/.runtime"
python3 -m second_brain --vault .. demo --port 0
```

Open the URL printed in the terminal. Choose **Личное** (Personal), select the question about the spare key, then choose **Открыть источник** (Open source). The same vault includes decisions from two IT projects and notes on a fragrance sample. Press **Ctrl+C** in the terminal to stop the demo. [Remove demo records and keep your own](docs/guide.md#убрать-демоданные-и-оставить-своё)

## Open your vault in Obsidian or a browser

- **Obsidian Desktop.** Choose **Open folder as vault** and select `MyVault`. Start at `Home.md`. For the local dashboard and Gantt charts, enable **Второй мозг** (Second Brain) in **Settings → Community plugins**, then select its ribbon icon. If you move the vault, set **Папка программы** (Program folder) to its new `.runtime` folder and click **Применить** (Apply). [Obsidian plugin guide](plugins/obsidian-gantt/README.md#подключение)
- **Browser.** From `MyVault/.runtime`, run `python3 -m second_brain --vault .. work --port 0` and open the URL it prints. Use **Входящие** (Inbox) to capture text, files, or screenshots. **Карточки** (Cards) opens your records. Press **Ctrl+C** in the terminal to stop the server.

The installer places the program under `.runtime/` and the vault’s agent skills under `.agents/skills/`.

## Everyday workflows

| What you want to do | Where to start (guides in Russian) |
| --- | --- |
| Keep the conclusions from an AI conversation in your inbox | [Capture a conversation](docs/guide.md#сохранить-результат-разговора-с-ии) |
| Trace a meeting decision back to the original | [Process a meeting](docs/guide.md#разобрать-встречу-и-открыть-карточку-человека) |
| Track the same task across two plans | [Tasks and plans](docs/guide.md#одна-задача-в-двух-планах) · [Gantt editor](docs/gantt.md) |
| Write a weekly review or produce a report from a template | [Weekly reviews](docs/guide.md#недельный-обзор) · [Report templates](docs/guide.md#отчёты-и-шаблоны) |
| Check which original files and citations can still be opened | [Vault checks](docs/vault-check.md) |

<a name="обновление-из-пакета"></a>

## Update an existing vault

1. Make a full copy of the vault **outside its folder**, including attachments and hidden directories. Keep this backup and pick a familiar note or plan with a source link.
2. Extract the new ZIP separately. From the extracted folder, run the installer on a **second copy** of the vault, for example `python3 install.py "../MyVault-trial"`. Open the note or plan in that copy, compare its contents, and follow its citation.
3. Once the trial succeeds, stop the live vault’s local dashboard. Run the installer again with the live vault’s path, for example `python3 install.py "../MyVault"`. Reopen the dashboard and repeat the same check.

The installer checks managed files against `.runtime/package-manifest.json` and reports local conflicts by path. For a legacy installation, it may ask for `--backup-dir`. Give it a new directory outside the vault for the program files it replaces. If a skill has conflicting edits in both `.runtime/.agents/skills/` and `.agents/skills/`, merge those edits before retrying.

To check compatibility first, open the vault in Codex and ask about your installed version.

> $brain-update Check what changed upstream and whether I can update with my local settings and skill edits.

If your installation predates this skill, give Codex the vault path and the `.agents/skills/brain-update/` directory from a fresh copy of the repository. [Update skill](.agents/skills/brain-update/SKILL.md)

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| `No module named second_brain` | Run the command from the installed vault’s `.runtime` folder. It contains `second_brain/__main__.py`. |
| The installer reports `Permission denied` or `Operation not permitted` for the vault folder | Open its parent folder in your coding assistant and run the install request with the vault’s folder name. Check that you can create files in the parent folder. |
| `no such module: fts5` | Use a Python build with SQLite FTS5 enabled. [Python downloads](https://www.python.org/downloads/) |
| The dashboard port is busy | Start `work --port 0` to choose an available port. Use the URL it prints. In Obsidian, choose a free port in the plugin settings. |

To build the installer yourself, run `python3 tools/build_package.py` from the repository root. It writes `dist/second-brain.zip`. Clean-machine installation and restore checks on macOS and Windows are still on the roadmap. [Roadmap](ROADMAP.md#порядок-поставок) · [Project tests](docs/guide.md#проверки-проекта)

<a name="плагин-для-codex"></a>

## Codex plugin

<details>
<summary>Set up the optional plugin to open the dashboard inside Codex Desktop</summary>

Use a Codex CLI that provides `codex plugin`. Download and extract the [project source](https://github.com/slava8519/silver-system/archive/refs/heads/main.zip) to a permanent folder. Run the following from that folder. If you already built the marketplace, start with the second command and use its permanent path.

```sh
python3 tools/build_codex_plugin.py
codex plugin marketplace add ./dist/codex-marketplace
codex plugin add second-brain@second-brain-local
```

In a new Codex chat, ask `$second-brain:brain-setup` to connect your existing vault or create a new vault in a folder you name. Under **Plugins**, choose **Второй мозг → Открыть админку** (Second Brain → Open dashboard) and press **Enter**. In a vault chat the plugin opens that vault. Elsewhere it uses the last one you selected. You can also specify a vault path in your request.

</details>
