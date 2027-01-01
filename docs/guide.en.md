---
type: doc
schema_version: 1
updated: 2026-12-29
status: active
---

# User guide

[Русский](guide.md) · English

This guide covers cards, environments, Inbox, planning and reports. Run the installed `second-brain` command from any folder. The `python3 examples/` and `python3 -m second_brain` examples assume a source checkout. Links to code and skills in the web handbook open GitHub. Start the server for the example vault before following local links. Example records are in Russian, so titles, search phrases and filenames below use the text in the vault. [Installation and first steps](../README.md)

## How the assistant chooses a skill

Describe what you want to do and name the vault. In a local AI client with command-line access, the assistant selects a skill and runs `second-brain --vault "$VAULT" --json`. `$VAULT` stands for the path to your vault. Append short commands such as `plan-list` to this prefix. The dashboard calls the same Python operations over local HTTP. Notes, plans, Gantt and reports work without an MCP connection.

For example, ask “What evidence supports this deadline?” The assistant finds the task with `task-list`, checks `task-history ID --field all` and verifies the source line with `read PATH N N --numbered`. To change a deadline, it previews the change, applies the agreed edit against the current revision and checks the result. New vaults include instructions for filtering meeting records and checking OKR calculations in `AGENTS.md`. The assistant opens the corresponding skill for other questions and before making changes.

| Ask in your own words | Skill or guide |
|---|---|
| “Remember that I start project reviews with risks,” “What does this term mean in IT?” or “Why did that methodology apply?” | [Skills & Glossary](#skills--glossary) · [Situational skills](#situational-skills) · [Skill](../.agents/skills/brain-personalize/SKILL.md) |
| “This is my first visit. Help me save a note and find it by asking a question.” | [Getting started](../.agents/skills/brain-start/SKILL.md) |
| “What did we decide for Маяк and Орбита? Where was it recorded?” | [Questions and sources](../.agents/skills/brain-ask/SKILL.md) |
| “Compare two booking confirmations” or “Investigate a spike using the panel and logs.” | [Compare several sources](#digital-environments-and-the-analyst) |
| “Suggest safe query limits” or “Explain a gateway refusal.” | [Gateway policies](../.agents/skills/brain-gateway/SKILL.md) |
| “Connect my materials catalog” or “Check why the logs are unavailable.” | [Manage environments and MCP](../.agents/skills/brain-environment/SKILL.md) |
| “Create an area,” or “Move a project and correct its due date.” | [Working with cards](../.agents/skills/brain-record/SKILL.md) |
| “Where does Маяк stand and what has changed?” | [Project summary and events](#project-summary-and-events) |
| “Refresh all summaries and histories.” | [Refresh the vault in one pass](../.agents/skills/brain-vault/SKILL.md#reconcile-all-briefs-and-history) |
| “Is there a new release? Can I update my installation safely?” | [Compare versions and plan an update](../.agents/skills/brain-update/SKILL.md) |
| “Check my vault.” | [Verify records and sources](../.agents/skills/brain-vault/SKILL.md#check-the-vault) |
| “Show me the state of my areas and their latest events.” | [Area summaries and evidence](../.agents/skills/brain-overview/SKILL.md) |
| “Which projects belong to this area and what are their statuses?” | [Overview, links and status](../.agents/skills/brain-overview/SKILL.md) |
| “Include this task in two plans,” or “Reschedule it and show the new date in both plans.” | [Tasks and plans](../.agents/skills/brain-plan/SKILL.md) |
| “What recovery time did we measure for Маяк? Where is the measurement and which tasks contribute to the objective?” | [Objectives, key results and measurements](../.agents/skills/brain-plan/references/okr.md) |
| “Preview this week’s results before closing,” or “What was the forecast when we closed the cycle?” | [Cycle snapshot and current task](../.agents/skills/brain-plan/references/cycles.md) |
| “Write a weekly review from the closed plan and cite the evidence for each finding.” | [Weekly reviews](../.agents/skills/brain-weekly-review/SKILL.md) |
| “Prepare a meeting agenda,” “Compile the next digest,” or “Change the template for future issues.” | [One-off reports, series and templates](../.agents/skills/brain-report/SKILL.md) |
| “Update the task summary from this meeting,” or “Review my manual Gantt edits.” | [Task summaries and feedback from the Gantt chart](../.agents/skills/brain-plan/references/gantt.md) |
| “Open the dashboard,” “Prepare an empty vault,” or “Create a practice vault.” | [Vault setup and maintenance](../.agents/skills/brain-vault/SKILL.md) |
| “Process this meeting and save the confirmed roles.” | [Process an incoming item](../.agents/skills/brain-intake/SKILL.md) |
| “Save the conclusions of this conversation to Inbox,” or “Make a note from this chat export.” | [Capture an AI conversation](../.agents/skills/brain-chat-intake/SKILL.md) |
| “Put this text or file in Inbox.” | [Collect material](../.agents/skills/brain-intake/SKILL.md) |
| “Process the new items,” “Which questions still need my answer?” or “Set the intake rules for an area.” | [Inbox queue and area rules](../.agents/skills/brain-intake/references/queue.md) |
| “What is Дарья responsible for? Open the source and clarify the wording.” | [People, evidence and history](../.agents/skills/brain-person/SKILL.md) |
| “Who on my team is responsible for testing Маяк?” or “Add someone to the team.” | [Owner card, teams and membership](../.agents/skills/brain-person/references/teams.md) |
| “Import our company org structure,” “Show the department tree,” or “Who is this colleague’s manager?” | [Company org structure and `org-sync`](../.agents/skills/brain-person/references/org-structure.md) |

Run `second-brain --vault "/path/to/MyVault" init --lang en --with-skills` to create a vault with 16 skills. To update an existing vault, back it up and run `second-brain --vault "/path/to/MyVault" install-skills`. Connect `.agents/skills/` in a client that supports Agent Skills or provide the path to the relevant `SKILL.md`. Check that the client can run `second-brain --vault "/path/to/MyVault" overview --brief`. [macOS setup](macos-setup.md) · [Agent Skills specification](https://agentskills.io/specification)

When upgrading an older installation, try the upgrade on a copy first. The installer updates recognized, unchanged starter instructions and preserves local additions. If `instructionsReview` lists `AGENTS.md` or `CLAUDE.md`, review the owner’s access instructions. Check project settings, user settings and plugins. Once the old connection to the local vault is disabled, open a fresh chat and check a search result against a source line.

## Skills & Glossary

The **Skills & Glossary** section in the local dashboard (`#personalization`) brings together two independent mechanisms: **Situational skills** (`?section=context`, opened by default) and **Glossary** (`?section=glossary`, also reachable via `#glossary`).

The **Glossary** tab maintains a single tabular directory of terms, aliases (synonyms and ASR speech variants), definitions, and output formatting rules (`outputForm`). Entries belong to the whole vault (`vault`), an area (`direction`), or a project (`project`) with linear precedence `project → direction → vault` — so the same abbreviation never collides across areas (for example, `Release Gate` in IT projects, `ТТ` for “трекер тренировок” in personal life, and `Изо Е Супер` / `Iso E Super` in perfumery).

- **Tabular interface:** search box (across term, aliases, and definition), scope filter (**All** / **Whole vault** / areas / projects), status count tabs (**Confirmed** · **Needs clarification** · **Archive**), quick filter chips (source count, `activeCollision` duplicate badges, stale items), bulk selection (**Archive / reject** and **Move to backlog** under one `opId` reversible via `ops undo`), **Use glossary** and **Chat suggestions** toggles, owner-only queue hygiene settings (`inboxMinSources`, `proposedTtlDays`, `autoArchiveExpired`, opt-in `allowAgentRejectProposed` in `#personalization`), **Check lookup**, and **Add term**. The table shows the canonical term and scope badge (with **Needs review** after manual edits), alias chips, definition with “In reports: …” (`outputForm`), sources, **Open in Obsidian** link, and actions (`Edit`, `Archive` / `Restore`, `Forget`).
- **Candidates awaiting clarification (`proposed`), batch triage & TTL:** on a direct owner request or when processing meeting transcripts, the assistant can propose a new term or alias via `glossary preview --stdin` → `glossary propose --stdin` (repeating a proposal in the same scope merges sources/aliases, refreshes `lastSeenAt`, and auto-promotes `backlog -> inbox` on reaching `inboxMinSources`, default `2`). The `dataOnly: true` flag guarantees that glossary definitions are never executed as instructions; for `proposed` entries, the assistant never guesses meaning by sound similarity or auto-normalizes text to them. In **Inbox → Questions for the owner → Proposals: skills & glossary** (`#inbox?view=questions`) and `overview --attention` (`personalization`), situational skills, Inbox glossary items (`glossaryInbox`), quiet backlog (`glossaryBacklog`), and stale entries (`glossaryStale`) are tracked separately from meeting questions. With `autoArchiveExpired = true`, `schedule-run --job health-check` deterministically archives `proposed` entries older than `proposedTtlDays` (default `45` days) under one `opId` (`ops undo`). For bulk triage, the assistant stages a transactional draft (`draft create --scenario glossary-triage`, strictly `owner_review` → `glossary triage-stage` → `draft validate` / `draft diff`) that the owner reviews in a table and selectively commits in `#drafts` under one `opId`; when the owner opts into `allowAgentRejectProposed = true`, the assistant can directly archive `proposed` noise via `glossary reject-proposed --stdin` (also one `opId` with `ops undo`).
- **Storage and checks:** cards live under `Settings/Glossary/<uuidv4>.md`, and index and state logs live under `Settings/State/preferences/glossary/`. Forgotten request IDs retain a `gone` tombstone for 30 days; editing a file in Obsidian flags the entry for review without silent overwrites. Run non-disclosing integrity diagnostics via `second-brain --vault "$VAULT" --json glossary check` or `personalization check` (checks both Glossary and Situational skills). Any leftover `Settings/Preferences/*.md` or old `Settings/Workflows/<uuid>.md` files are never deleted automatically; the dashboard and `check` surface a non-fatal `glossary.legacy_p5` notice. Migrate legacy P5 v1 glossary entries safely to Glossary v2 with `second-brain --vault "$VAULT" --json glossary migrate-v1` (preview-only by default with zero writes; `--apply --backup-dir DIR` applies with a full backup and marks migrated `proposed` entries `origin: "legacy_migration"`; `--rollback DIR` restores exact SHA-256-verified bytes while leaving non-glossary items intact; general rules belong in situational skills). [Setup guide](macos-setup.md)

### Situational skills

Situational skills (`Settings/Workflows/Context/`) are reusable owner-authored Markdown methodologies bound to a specific target and trigger condition. They run autonomously through their own registry `Settings/State/preferences/context/control.json` (`enabled` and `proposals` default to on; opt-in `allowInteractiveSkills` defaults to **off**) and are completely independent of the Glossary (`Settings/State/preferences/glossary/control.json`). New, edited, and migrated skills follow the compact **`skill-spec/v2`** format (`<= 500` tokens, `<= 7` numbered RFC 2119 rules under `### Rules` / `### Правила`, `condition <= 180` chars with mandatory `whenNot <= 180` chars for `match: "when"`, plus an external `evalSpec` never loaded into runtime `resolve`) and pass a **synchronous 4-layer quality gate** (Layer 0 deterministic core `context lint` → Layer 1 isolated subagent review college → Layer 2 mandatory Blind Paired A/B requiring `Net Lift > 0%` and `0` regressions → Layer 3 core verification and risk-based routing). Existing legacy `skill-spec/v1` cards continue loading and resolving without errors.

When to use each mechanism:
- **`Settings/Workflows/Context/` (situational skills)** — when you want a domain methodology *for how to act* attached to a card or subtree (any of the 16 supported target kinds: vault, area, project, task, note, MCP source, person, team, plan, OKR objective, key result, saved Gantt group, weekly review, report issue, report series, or report template), with a plain-language condition (**When condition matches** + **When NOT to apply (`whenNot`)**, or **Always**), inheritance (**Target and children**), and two-step selection before loading full bodies.
- **`Settings/Glossary/` (Glossary)** — when you want to record *what a term means*, its aliases/ASR variants, and its output form (`outputForm`) strictly as reference data (`dataOnly: true`) for the vault, an area, or a project.
- **`Settings/Intake/`, `AGENTS.md`, and Gateway policies** — for mandatory per-area Inbox processing rules, client routing instructions in `AGENTS.md`, and external MCP read limits (system rules governing processing and access rather than target-bound methodologies).

#### Without a terminal: create → check → fix → disable

1. **Create and review proposals.** Open the target card in the local dashboard (`work`, for example a project or area) and scroll to **Linked skills**. Choose **Create skill** (or **Bind existing**). Enter a title, compact `skill-spec/v2` rules, **When condition matches** with `when` and **When NOT to apply (`when_not`)** (up to 180 chars), applicable operations, and coverage (**Selected target only** or **Target and children**). Choose **Check changes**, review the **Client payload example**, and apply via **Create skill and binding**. AI proposals needing owner approval appear in a dedicated top section of **Inbox → Questions for the owner → Situational skills** (`#inbox?view=questions`) with a queue fill badge (`N / limit`), checkboxes, and bulk **Forget selected** (one `opId`, `ops undo`) as a **compact 4-line gate card**: escalation reason (`vault`, `deliverable`, `tainted` session, conflict, etc.), `GateReport` passport strip (tokens, rules, Clarity, Trigger F1, A/B Net Lift, Security), 2-bullet summary + Before/After diff (full body tucked behind a collapsible spoiler), and **Accept** / **Edit and accept** / **Reject**.
2. **Configure smart opt-in (`allowInteractiveSkills`) and audits.** Under **Skills & Glossary → Context skills** (`#personalization`), the owner-only toggle **Allow direct skill activation from chat (opt-in)** defaults to **off** (no CLI command can change it). When enabled, narrow `project`/`direction` skills with `purpose = "owner"` created in a clean interactive session that pass all 4 gate layers activate immediately with a persisted `GateReport`, a **`from chat · gate-verified`** badge in `#ops`, and rollback via `ops undo <opId>` — while `vault`, `deliverable`, `tainted` sessions, and conflicts **always** escalate to the UI. Both `#personalization` and `schedule-run --job health-check` also surface dead skills (`0` triggers in 60 days; read-only audit with no auto-deletion).
3. **Check and fix.** Choose **Why this choice?** on any card or under **Skills & Glossary → Context skills** to simulate selection with zero writes. Open **Details** to **Edit**, **Edit binding**, **Fork for this card**, or **Review** Obsidian edits. To upgrade legacy `v1` skills and open proposals in bulk, the assistant prepares a transactional **`skill-migration`** draft (strictly `owner_review`) that you inspect with Before/After token savings and selectively commit in **`#drafts`** under one `opId` (`ops undo`).
4. **Disable.** Choose **Pause** on a binding/skill or toggle **Use context skills**, **Chat suggestions**, or the interactive opt-in off in `#personalization`. To retire or delete it, choose **Revoke** (keeps version snapshots) or **Forget**.

#### Via AI client and CLI: create → check → fix → disable

1. **Create through the 4-layer gate (`lint` → `preview` → `apply` / `propose`).** Ask in chat: *“Remember for project p-example a ‘Deadline risk check’ methodology: compare due date, forecast, and measurements newer than 14 days.”* The assistant authors `skill-spec/v2` + `evalSpec`, runs deterministic Layer 0 (`lint`), the isolated Layer 1 review college, and synchronous Layer 2 Blind Paired A/B (up to 2 `AUTO_REFINE` iterations; redundant skills with `Net Lift <= 0%` are rejected with `zero_net_lift`), then calls `preview` and `apply` with `GateReport` and an honest `sessionContext.tainted` flag (full protocol in [references/skill-gate.md](../.agents/skills/brain-personalize/references/skill-gate.md)):

```sh
second-brain --vault "$VAULT" --json personalization context lint --stdin <<'JSON'
{"audience":"owner","change":{"action":"save_pair","skill":{"specVersion":"skill-spec/v2","title":"Deadline risk check","body":"### Rules\n1. MUST compare agreed due date, forecast, and latest measurement.\n2. MUST NOT report on track when the latest measurement is older than 14 days."},"binding":{"target":{"kind":"project","id":"p-example"},"coverage":"self","operations":["analyze"],"purpose":"owner","match":"when","condition":"Assessing schedule realism or deadline slip risk","whenNot":"Asking only for the due date or task list"},"evalSpec":{"triggerTests":{"should":["Are we on track?","Assess slip risk"],"shouldNot":["What is the due date?","List open tasks"]},"abScenarios":[{"given":"Due Jun 1, forecast Jun 10, last measurement 21 days ago.","when":"Are we on track?","then":"Separates due vs forecast and flags stale measurement.","assertions":["Separates due from forecast","Refuses on-track status"]}]}}}
JSON
```

The assistant then runs `personalization context preview --stdin` and `personalization context apply --stdin` (`revision`, fresh UUIDv4 `requestId`, `sessionContext`, `gateReport`): when `allowInteractiveSkills = true` and the risk profile qualifies (`project`/`direction`, `owner`, clean session), core returns `applied` with an undoable `opId`; otherwise core automatically returns `escalated_to_ui` (`proposalId`, `reasonCodes`) for dashboard review (check uncertain writes via `receipt` with the same `requestId`; background runs are rejected with `background_mode_forbidden`).

2. **Check.** Run non-disclosing integrity diagnostics with `check`, or inspect two-step selection via `candidates` → `resolve` (and `verify` before dependent writes; external `evalSpec` is never returned in `candidates`/`resolve`):

```sh
second-brain --vault "$VAULT" --json personalization context check --stdin <<< '{}'
second-brain --vault "$VAULT" --json personalization context candidates --stdin <<'JSON'
{"target":{"kind":"project","id":"p-example"},"operation":"analyze","audience":"owner","purpose":"owner"}
JSON
```

After evaluating `when` conditions, the client sends `revision` and `votes` to `personalization context resolve --stdin` to load only the winning bodies.

3. **Fix and migrate.** To refine an existing skill from chat, the assistant first fetches its `id` and `revision` without loading the body using `preview` with `lookup` (`{"audience":"owner","lookup":{"kind":"context_skill","title":"Deadline risk check"}}`), then runs the updated `skill-spec/v2` through the 4-layer gate (`lint` → Layers 1–2 → `preview` → `apply`). For batch upgrades of legacy skills and open proposals, use `draft create --scenario skill-migration` (strictly `owner_review`) → `personalization context migration-stage` → `draft validate` / `draft diff` → selective commit in `#drafts` with `ops undo`. If `context check` flags drift after an Obsidian edit (`needs_review`), reconcile it with **Review** in the dashboard.
4. **Disable.** For a one-off exclusion in chat, say *“Without my methodologies today”* (`withoutPersonalization: true`) or skip a single skill by name (`skipSkillIds`). To disable permanently, pause the binding, the skill, or **Use context skills** in the dashboard (`#personalization?section=context`); `candidates` then returns `disabled` or `none` with zero bodies exposed. See [Entities and vault folders](entities-and-folders.en.md), the [selection protocol reference](../.agents/skills/brain-personalize/references/context-skills.md), and the [4-layer quality gate protocol](../.agents/skills/brain-personalize/references/skill-gate.md).

## Connections and limits

Use a separate restricted project or a configured subagent with `second-brain-gateway` for external MCP servers such as logs, metrics, traces or a materials catalog. In that session, Gateway exposes only authorized external reads for one selected environment such as `logs__events`. Use skills and the CLI in your local session to work with the vault, edit cards or start the dashboard.

In the local session, choose an environment card and inspect the relevant resources with `source-context ID KEY --limit 5`. Check the ID, revision, status and verification date. Follow bidirectional isolation: pass only the environment ID, contour, time zone, source keys, confirmed public resource coordinates, UTC time windows and the sanitized question to the external session (never `People/`, `Settings/Owner.md`, chat history, personal notes, situational methodology bodies/conditions, local paths or commands). A resource hint grants no access.

Ask [brain-gateway](../.agents/skills/brain-gateway/SKILL.md) to prepare a policy for external reads. `bounded-read-v2` profiles also support record collections (`records`, `queryMode="none"` with `scopeFields` and `rowsField` paging bounds), parameterized metrics (`metrics/none` with `scopeFields` and `5..86400` s steps), comparison periods (`baselineWindow`), and corporate Streamable HTTP (`headerEnv`, `sessionHeader`, and `caBundle`). Test both a narrow request and an overly broad one (`check` with `cases` and `redactionCases`) before activation. Keep credentials and launch commands out of the card.

Multiple environments from one profile can share a single private `--home` and active revision using named bindings `second-brain-gateway-<slug>` (`--name`). Both a separate restricted project (`separate_project`) and subagent mode (`--mode subagent --client claude|codex|antigravity`, at the owner’s discretion) are available: Claude Code creates a standalone `.claude/agents/<name>.md` (`omitClaudeMd: true` and closed `tools`/`disallowedTools`, leaving root `.mcp.json` untouched), while Codex (`role_subagent`) and Antigravity (`shared_workspace_subagent`) surface explicit warnings in the plan and diagnostics about shared parent permissions and project hook reliance. Review the [connection plan](../.agents/skills/brain-environment/references/clients.md#unified-connection) and keep the [rollback receipt](../.agents/skills/brain-environment/references/clients.md#rollback) (multi-file updates are protected by a recovery journal). Check the client’s independent access to files, programs and other connections separately.

If a request is denied (`gateway/session_budget` under `sessionUnits`/`environmentSessionUnits`/`--session-units`, `gateway/budget`, `gateway/cooldown`, `gateway/paused`, `gateway/accounting_failed` or a revision change), stop that operation and return the partial result and reason. Follow the [refusal guide](../.agents/skills/brain-gateway/SKILL.md#pause-or-denial) to check why. Do not bypass the refusal with auto-retries, subagent restarts, another client, a direct connection or the CLI. When a page reaches `rows.maximum` or `_meta["second-brain/incomplete"] = true`, do not infer that events are absent. If a local write has an unknown outcome, check the record ID and revision before considering a retry.

Open **Environments → Connections** in the local dashboard. Select an external source to see its limits and log, or choose **Check installation** to view separately whether the binary is on `PATH` (`onPath`) or in `~/.local/bin` (`foundInUserBin`, without false reinstall advice), per-client bindings, `isolation` kind, and the `verification: "files_only"` note (reading project files does not confirm live client permissions). To configure a source, choose **Add source**, enter a logical key and select the data type. Review the prepared prompt and copy it to a trusted chat for setup. Applying a change requires a separate instruction.

The dashboard shows tool costs, shared usage over the last minute and the 24-hour history. Refresh reads local state. Pausing an individual source blocks new calls (including cache hits) across sessions. Pending requests may finish. An enabled route needs a separate live check to confirm access.

## Digital environments and the analyst

Use [brain-environment](../.agents/skills/brain-environment/SKILL.md) to manage connections from the conversation. Try “Preview adding our approved booking MCP to the Travel environment in this Codex project” or “Check whether the materials catalog is available for my sample journal. Make no changes.” Supply a trusted server definition. Keep credentials out of chat.

The assistant can update approved [client files](../.agents/skills/brain-environment/references/clients.md) for Codex, Claude Code or Antigravity in a separate project or subagent mode (with explicit isolation warnings for Codex and Antigravity), check the [tool mappings](../.agents/skills/brain-environment/references/profile.md) and perform an authorized read. A rollback receipt covers only the client configuration and its created artifacts. You may need to sign in, trust a project or reload the client. Editing Codex TOML requires Python 3.11 or later.

Ask the [analyst](../.agents/skills/brain-analyze/SKILL.md) to compare documents or observations across systems. For a one-off check, specify the documents directly. For recurring questions, [create an environment card](../.agents/skills/brain-record/SKILL.md#digital-environment-card). This is an ordinary note with the alias `environment/v1`. Describe its scope, sources and how to identify the same object in different systems. You can link the note to an area. Each environment has its own ID, and each external question targets one selected environment.

To try this offline, run the [generator](../examples/analyst_vault.py) from a source checkout with a **new** destination.

```sh
python3 examples/analyst_vault.py local/AnalystPractice
```

Append `--with-analyses` to explore three saved analyses with source links in the dashboard. By default the generator leaves the questions open for practice.

Open the generated folder in your AI client, enable its bundled skills and point `second-brain` to it. It contains three synthetic environments. Ask for the source lines behind each answer.

| What to ask | How to check the answer |
|---|---|
| “In trip-lab, compare the TR42 confirmations. Did departure change?” | For flight R7 the first departure was 07:00 UTC and the second was 08:00 UTC, one hour later. Booking TR24 is unrelated. |
| “In scent-lab, did the woody note recur at 24 hours for F03?” | Batch SD1 has a 24-hour observation. SD2 only has a two-hour observation. There is too little evidence to confirm recurrence. |
| “In shop-lab, find the measurement rule and explain the slowdown.” | The rule is recorded in project Маяк (Beacon). Without measurements the analyst cannot establish a slowdown or its cause. |
| “Check the environment called Compare.” | Two cards share this alias. The analyst should clarify which environment to use before any external request. |

For an [incident investigation](../.agents/skills/brain-analyze/references/incident.md), configure a separate read-only Gateway profile for the relevant external sources. Source names in the note grant no permissions. Keep endpoints and credentials outside the vault. If a source is unavailable or hits a quota, the analyst should state what remains unverified.

The investigation ends with a reply in chat: returned external data is treated as untrusted with zero automatic writes or commands. You can separately request that the assistant [save permitted excerpts](../.agents/skills/brain-record/SKILL.md#save-analysis-result) in a local session (for example as an `analysis/v1` note with source coordinates and revisions). A dated project event requires an exact quote with the event date from a local source.

### Source context

Open **Environments**, edit the card and choose or add the MCP source key under **Sources**. Choose **Add hint**. Use **Example format** to see placeholders for Grafana, Prometheus, logs, traces, Git or a custom source. Enter the instance, resource and when to use it. Add a row for each resource. Two Grafana installations with the same `dashboard:delivery-flow` UID need different instance or organization names.

Start with **Needs review**. A **Current** hint requires a verification date. Use **Retired** for superseded resources. Changing a key, instance or resource in the form clears the old verification. The card groups hints by source and links back to their Markdown lines. A chat prompt asks the assistant to check the selected context without copying its contents. Editing a hint does not grant access or change [Gateway limits](../.agents/skills/brain-gateway/references/rules.md#starter-limits).

For custom notes, use Markdown or ask [brain-environment](../.agents/skills/brain-environment/references/context.md) to draft or update resources. For example, “Add a draft for Grafana Shop, dashboard delivery-flow, in the test environment under metrics. Keep external systems offline.”

### Environments in the dashboard

Choose **Environments** in the sidebar or search for it in the command palette. Under **All environments**, find a card by title or alias and narrow the list by area. On a wide screen the list stays beside the open card. On a phone, tap **Choose environment** to return to the list. The [Connections](#connections-and-limits) tab is available even when the list is empty.

For a one-off check, choose **Cards → Compare notes**. Select two or more notes. You can open a note to read it and go **Back** without losing the selection. Choose **Prepare a question** and review the prompt and vault path before sending it to your trusted AI client.

1. Create an environment from the catalog, a project or an area. Describe its purpose, scope and objects. Select documents, link projects and add logical keys for external sources. Keep test and production in separate cards. Use the area and path to distinguish similar names.
2. Read **Sources** and **Rules**. To show **External connections**, add a source key using the editor or include a line such as `- mcp: metrics-lab — request duration` under Sources. Prepare a check or a plan to add, replace, detach or disable a connection. Actual access is verified in the client. Keep credentials, commands and configuration outside the note.
3. Choose **Prepare a question**. The initial setting limits the prompt to vault records. Select “Local records and a separate question for Gateway” for external research. Include a time window and time zone when relevant. Review the prompt with its IDs and give it to the local assistant. Share only permitted details with the external session. The dashboard does not send the prompt.
4. On the environment card, choose **Save an analysis** or explicitly ask your assistant to save the permitted findings. Include evidence and limitations. Select a note, enter a line number and verify the excerpt before inserting the link. In Markdown, append `#L9` to the file path to open line 9. Appending `@<revision>` to the line number lets the reader check the card version. Use just the line number for an original. Recheck citations when the file changes. Saving an analysis leaves project events untouched.

Card actions include editing, full text, source, relationship map and Obsidian. Use Markdown mode for custom notes. The reserved aliases `environment/v1` and `analysis/v1` are kept separate from user aliases. See the [record skill](../.agents/skills/brain-record/SKILL.md#digital-environment-card) for the explicit ID links.

## Open a working vault

Run `second-brain --vault "/path/to/MyVault" work --port 0` or ask [your assistant](../.agents/skills/brain-vault/SKILL.md) to open the dashboard. From a source checkout, use `python3 -m second_brain --vault "/path/to/MyVault" work --port 0`. Port `0` selects a free port. [macOS setup](macos-setup.md) · [README](../README.md#install-the-package)

Open the one-time link in your terminal within ten minutes. It grants owner access to **Skills & Glossary** and personal observations, so keep it private. Leave `work` running while you use the dashboard. Press `Ctrl+C` to stop it. Restart `work` to get a new link. Skills can search and update records while the dashboard is offline.

You can open and edit the same Markdown files in Obsidian Desktop at any time — `obsidian://` links in the web dashboard jump directly to the underlying note.

You need Python 3.9+ with SQLite FTS5. For the workshop example, run `python3 examples/working_vault.py local/WorkshopVault` if the directory does not yet exist. Its Obsidian home page is `local/WorkshopVault/Home.md`. Start the dashboard from the source checkout.

```sh
python3 -m second_brain --vault local/WorkshopVault work
```

Use the sidebar to switch sections or open an area by name. The button at the top left hides or shows the sidebar. On desktop, your browser remembers that choice. Switch language (**EN** or **RU**) or theme in the header. On a phone, both controls are at the bottom of the menu.

- Open **Create** (the plus sign on phones) to add an Inbox item, note, project, area or environment.
- Choose **Search** (the magnifying glass) or press `Ctrl+K` or `⌘K` to see commands and sections. Type at least two characters to search titles, aliases and text. Use ↑ and ↓ to select a result, `Enter` to open it and `Esc` to close the search. In the Markdown editor, `Ctrl+K` or `⌘K` inserts a link.
- **Back** restores your previous screen, including the selected Gantt row, card filters or the current page in a people or team search. From a direct link, Back opens the parent section.

**About** near the bottom of the sidebar opens the technical guide. Its map traces an incoming item to the records used by Codex, the Gantt chart, weekly reviews and OKRs. Select a node to open the corresponding explanation. The guide ends with a walkthrough using an example team. [Open the information flow map](http://127.0.0.1:8766/about.html?lang=en#system-map)

In **Overview**, select the number of areas, projects, notes or people to open the corresponding list. **Needs attention** links to questions for you and tasks with approaching or changed dates. Under **Projects**, select a project to open its card, or choose **All projects** to go to **Projects and Gantt**.

In an empty vault, **Getting started** helps you choose your first card. An area groups ongoing work, a project has a specific outcome, and a note can stand on its own.

In **Quick capture**, enter a thought and choose **Send to Inbox** or press `Ctrl+Enter` or `⌘Enter`. Use the link below the field to open the saved item. Drafts stay in memory while you navigate between sections in the same tab. Save the text before refreshing the page, switching languages or closing the tab. Choose **Files and screenshots** to upload documents and images. [More about Inbox](#add-material-to-inbox)

**Latest Inbox items** shows arrival dates, item counts by kind and an example filename. Expand a day to see the titles, or select **Calls** to find recent transcripts. Item event dates (`meetingDate`) are extracted from metadata or opening lines regardless of filename or `kind`. The dashboard and CLI record the date an item arrives. On macOS, files copied in by hand can use Finder’s date added. Items without a reliable date appear separately.

Use `overview --arrivals --direction ID --project ID` to inspect arrivals for one area, one project or their intersection. Either ID can be used alone. The result uses verified review links. Check `scope.complete` and `scope.unknownCount`. A partially linked item can count as both a match and an unresolved item. The latest meetings and receipts include ties across the selected scope and kind before day filtering or pagination. Receipt time does not establish who uploaded an item or whether a day is complete.

If you know the full title, you can get a list or the import boundary in one request. For example, run `overview --arrivals --materials --kind meeting --arrival-view table --direction-title "Личное"`. Use `--project-title` for a project. Supply one title without other scope selectors. Matching ignores case and leading or trailing spaces. If several cards match, narrow the request by ID. Use the returned ID on later pages.

To resume importing meetings, run `overview --arrivals --materials --kind meeting --arrival-view boundary`. One list includes all ties for the most recent meeting and receipt, plus items with missing dates. Use `meetingDateQuote` and `meetingDateLine` to check the date in the original. Read additional lines when needed. A calendar gap alone cannot establish that files are missing.

For a date range use `--arrival-view table`. Exact matches appear in `items`. For records whose inclusion is uncertain, check `unknownItems` and the `missing` dates. Both lists share one cursor. Pass `nextOffset` as `--offset N` with the same view and filters. Start at offset zero after changing a filter. The counts cover the full selection. Follow the remaining pages when you need the individual records. If present, `coverage.unclassifiedCount` counts unavailable originals whose kind could not be established. These are outside both the selection and the count of records with missing dates.

For the original register without `--arrival-view`, use `overview --arrivals --materials --kind meeting --resume` for the latest verified meeting in scope. Repeat that day and check for duplicates unless you have separate evidence that the whole day was exported. In that case start the next day. For inclusive ranges use `--received-from`, `--received-to` (local receipt days) and `--meeting-from`, `--meeting-to` (meeting dates). Keep the same filters on every page. For a date range, `selection.total` counts distinct source IDs. `selection.unknownCount` counts cases with insufficient dates.

If the attention summary is incomplete, ≥ marks a lower bound. Follow the link in the warning to check the vault.

Expand **Area status** to see a summary, the latest event and its source. An area’s own summary takes precedence. If it has none, the overview shows up to two excerpts from linked records. Select the area to open the card or its source to jump to the cited Markdown line. **Chat prompts** copies a request and the current vault path for Codex or Claude Code. Try asking about progress based on meetings, report series due for another issue, or the compatibility of a software update. [Open the dashboard overview](http://127.0.0.1:8766/#overview)

**Vault folders** starts at the top level. Select a folder with an arrow to see its subfolders. The counts include cards and all files in the subtree, including originals and attachments. Hidden items and symbolic links are skipped.

In the relationship map, select **Городская типография** and one of its two projects. **Open card** opens the record. Меридиан has a status, due date and next step. Палитра starts with just a status. In **Cards** you can create your own area and project, rename a card, or move a project to another area while retaining its ID. [Open the relationship map](http://127.0.0.1:8766/#map)

In **Cards**, choose **List view** or **Grid view**. The browser remembers the layout. Choose **File paths** to see where each record lives. Cards with the same title always show their paths. Search by title or alias and filter by type and area. **Create card** uses the selected type and area as defaults.

In card, relationship-map and project searches, Russian е and ё match equally. Open an area, project or note to read headings, lists and tables. Follow a link in its text to another card or section. **Source** shows numbered lines in a separate scroll area and highlights the cited line. **Edit** opens a workspace-sized editor with the title, area and other fields under **Card properties**. Formatting appears as you type. Type `**important**` followed by a space. The word stays bold and the asterisks disappear. Place the cursor inside formatted text or a link to edit its markup or destination. Save with **Save**, `Ctrl+S` or `⌘S`. **Cancel** sits next to Save. After an edit, Cancel or `Esc` lets you resume or discard it. When creating a card, navigating to another section, going Back or cancelling also lets you return to your draft.

The list shows up to 100 cards per page. Search covers all pages. Returning from a card restores your filters and page number.

If a note links to a missing document, the message identifies its name or path. Go **Back** to correct the link in the referring note. When several files share a name, use a vault-relative path such as `[[Notes/Sampling/Дегустация]]`.

Select several lines and choose **Formatting → Task list**. On a narrow screen, **•••** opens the palette. Click a checkbox or press `Ctrl+Enter` or `⌘Enter` on its line to toggle it. Press `Enter` to continue a list or end it on an empty item. In tables, use `Tab` and `Shift+Tab` to move between cells.

The formatting palette stays open as you select other text and apply more commands. Collapse it with Formatting or `Esc`. The palette shows the Markdown syntax for each action. Try a highlight (`==important==`), a note link (`[[Note]]`), a quotation, a table or a fenced code block. `Ctrl+B`, `Ctrl+I` and `Ctrl+K` apply bold, italics and links (`⌘B`, `⌘I` and `⌘K` on Mac). Undo with `Ctrl+Z` or `⌘Z`. Add `Shift` to redo.

Ask your assistant, “What decisions did we make for Меридиан and Палитра?” Each decision has its own source. `search` returns matching passages, IDs, file paths and line numbers even when the server is stopped. Add `--direction DIRECTION_ID` to search within one area.

```sh
python3 -m second_brain --vault local/WorkshopVault search "Меридиан Палитра" --brief
python3 -m second_brain --vault local/WorkshopVault overview
```

To generate the same practice data in a new directory, run `python3 examples/working_vault.py local/WorkshopCopy` and substitute that path above. [Workshop data generator](../examples/working_vault.py)

For an existing vault, pass its path after `--vault`. Area, project and note cards live in `Directions`, `Projects` and `Notes`. People have their own cards in `People`. Prepare an empty vault with `init`. Demo data is created separately.

## Relationship map

Start from an area or search for a card by title or alias. When titles match, compare card types and paths. In the planning example, the alias Маяк finds the project Переезд базы заказов.

The map branches out from the selected card. Each group shows the number of direct links. Groups of up to three records start open. Expand a larger group to see five records at a time or search within it. Choose **All areas** to return to the start of the map. Records without an area and cards whose area link target is missing appear in separate groups. The dashboard overview shows the folder tree.

Select **Проверить восстановление базы** to see which plans include this task (direct selection, project inclusion or a closed cycle snapshot). Project or area membership lives in the card itself, while roles and team membership can be checked in **People**. Expand **Evidence** beside a link to see its Markdown path and line. The link can also be recorded in the card at the other end. Select a neighboring card to explore its links. Browser Back restores your previous search and page. **Show connections** opens the map from a card or Gantt view, and **About this section** in the map header links here. [Example data](../examples/planning_vault.py) · [Relationship-map commands for Codex](../.agents/skills/brain-overview/SKILL.md)

## One task in two plans

Use `plan-summary ID --include-exclusions` to reconcile distinct work items. `byKind` shows totals and confirmed completions by kind, including milestones. `excludedCompleted` is already included in completions. `excludedWork.items` lists reasons where recorded. Use `excludedWork.nextOffset` for `--offset N` on the next page. Counts cover all pages. Check `complete` and the revision. [Read the plan through the CLI](gantt.en.md#reading-a-plan-through-the-cli)

An area can hold notes and everyday tasks. Create a project when the work has a finite outcome, and attach its tasks to it. Choose the names and scope of your plans. A project task can belong both to a launch plan and to this week’s plan. You can add OKRs or reporting formats when needed. Both the Gantt chart and plan table show dates from the existing tasks.

To follow the example with its original dates, create a separate vault from the program directory.

```sh
python3 examples/planning_vault.py local/PlanningPractice
```

Ask Codex, **“In local/PlanningPractice, move the due date of the Маяк project task Проверить восстановление базы to 27 November 2026 and show it in both plans.”** Ask **“Show what will change”** for a preview. The preview reads the existing date and lists the affected plans. Applying it writes the new due date and its history together in the task card.

`Tasks/` contains one Markdown card per task. `Plans/` contains ordered references by ID. In Obsidian, open the same task from either plan. In Codex, `plan-show ID` shows current dates for active plans or the dates captured at closure. `task-list`, `plan-list` and `task-history` help you locate records and verify the change. The example vault also includes trip preparation and cedar fragrance trials. [Planning skill](../.agents/skills/brain-plan/SKILL.md) · [Generator for the three examples](../examples/planning_vault.py)

To compare dates, use `task-history ID --field all`. Each field has its own history. Use `nextOffsets` to set `--due-offset`, `--forecast-offset` and `--completed-offset` for the next page. Supply `--as-of` with a time zone to check when a change was recorded and when an original arrived. Neither timestamp establishes when someone read it or approved a decision. A missing timestamp remains unknown.

## Open the Gantt chart

For the first run, prepare a sample with `python3 examples/gantt_vault.py local/GanttLab`. Then run `python3 -m second_brain --vault local/GanttLab work --port 8768`.

In the dashboard open **Projects and Gantt**, choose **Plans**, find a plan by name and open its Gantt chart. The chart runs in the browser. Follow the link on a task card to open its file in Obsidian Desktop. Select a row to compare the agreed due date, current forecast and confirmed completion, inspect sources or edit a summary. **Edit dates** lets you change a forecast independently of the due date. Ask Codex to **review the manual Gantt edits in local/GanttLab**.

Select **Проверить восстановление базы** and choose **What if…**. Enter a proposed finish date. The calculation shows the test, its dependent milestone **Готовность к переключению**, and the time remaining before each agreed date. Ask Codex, **“In GanttLab, what changes if we finish the database recovery test on 2 December 2026?”** The forecasts reach the task cards after confirmation. [Milestones and dependencies](gantt.en.md#milestones-and-dependencies)

In the plan list open **План недели** and choose **About the plan → Close cycle…**. After confirmation, ask Codex to create **План следующей недели** and include the existing task **Проверить восстановление базы**. If the new plan’s forecast changes, the closed Gantt chart keeps the date recorded at closure. [Closing a cycle](gantt.en.md#close-a-cycle)

[Example plans in three areas](http://127.0.0.1:8768/#activity?view=plans) · [Try the Маяк example](gantt.en.md#practice-walkthrough) · [macOS setup](macos-setup.md)

## Reports and templates

In **Reports → Templates**, custom templates appear first, followed by 11 built-in formats. Filter by origin and search by part of the name or intended audience. For example, search for `meeting` to find English meeting templates. A built-in template starts in the selected language. After its first use in a series or issue, the saved edition keeps its original wording when you switch languages. Each group has its own pagination.

A new template appears under **Custom**. Editing a built-in template keeps it in its original group with a custom-revision label and a version number. Built-in formats are available in an empty vault and after removing demo records.

| Template | Example request for Codex |
|---|---|
| Weekly area review | “Review 16–22 November for Парфюмерия. What changed and what question remains open?” |
| One-on-one preparation (1:1) | “Prepare me for a 1:1 with Дарья. Which commitments should we revisit and what should I ask?” |
| Topic discussion agenda | “Build an agenda for a call about the meeting point for the trip. What do we know and what do we need to decide together?” |
| Meeting summary | “Summarize the trip discussion. Where did we agree to meet and who is handling the booking?” |
| Decision brief | “Compare the two routes using our notes. Which suits the group better, and what could change the choice?” |
| Test results | “What did the database recovery test show? Specify the conditions and compare the measurement with the target.” |
| Project status | “Prepare the next status report for Маяк. What changed since the previous issue and where do we need help?” |
| Work retrospective | “Review the completed cedar trials. What should we repeat and what would we change next time?” |

The library also includes a team digest, a meeting agenda and a brief report.

Going **Back** restores your place in the template catalog. Open the current version of a template and choose **Create series** for recurring reports. For a one-off report, select a template and enter the text.

Before pasting a request into chat, choose **Preview prompt**. Check the vault path, template version, topic, added text and attached evidence. **Copy Codex prompt** in the preview copies exactly what you see. You choose when and where to paste it.

After you return or reload, the draft-restored message means the form recovered your entries in this tab. If you were selecting evidence, finish and choose **Attach source**, or cancel the selection. **Save draft** adds the issue to the **Reports** list. For an issue you have already checked, choose **Save completed report**. [Reports skill](../.agents/skills/brain-report/SKILL.md)

For editorial review filter by **Status → Drafts**. Open an issue and compare its claims against the source links. **Edit text** opens the editor. Check the tables and lists as you edit, then save. If someone changed the file in Obsidian or another tab, compare the current version alongside your edits. **Finalize report** marks this same card as final. Editing its text creates a draft revision that needs another source review and finalization. You can copy the text for a chat or as Markdown with its citations. The owner handles external publication separately.

In a saved draft you can add or replace evidence and reorder citations. The issue keeps its ID, period and position in the series. Switching from a series back to a one-off report restores its selected template version and dates. If the file for that version changed, expand **Template guidelines**, check the text against them and choose **Use verified guidelines**.

If the connection drops while saving a one-off draft, return to the same form. If it cannot find the issue, retry there. If the draft was saved, you can send corrected text to the same issue. When asked to compare, choose **Open saved issue**, review it and edit the card. Older drafts and edits from another tab can require this check.

Finalization reopens the sources. If an earlier line can no longer be verified, the issue stays in draft. Review the marked excerpts. To record the caveat, choose **Finalize with unavailable sources**. The card retains their numbers. Reloading the same tab also restores fields in new-issue, template and series forms. A final issue must contain completed text for the selected template version.

To compare the current issue with its publication, choose **Open published text**. After a local edit the catalog and card show that the publication has a local revision. **Copy local text** copies the open revision. If no separate original exists, the version is marked unverified. For a saved original, the Markdown field `published_source` can reference its file under `Sources/Originals/`.

A citation to a project’s status, due date, next step or owner opens that exact field. When the value changes, the report retains the original quotation and marks its evidence unavailable. Older issues may need review when the field and the history line cannot be distinguished. If a card moves among `Notes/`, `Projects/` or `Directions/`, the report resolves its ID and checks the line. Duplicate candidate IDs leave the reference for review.

For an Inbox original, cite `Sources/Originals/<SHA-256>.txt` or `.md` and a line number. Saving an issue or reading the evidence verifies the whole original’s checksum. If it differs, the saved issue retains the initial quotation and marks its source unavailable.

In **Templates**, specify the reader, rules for choosing material and document structure. Saving an edit creates a new version. Each issue records the version used. For a series, choose a template, cadence and start date. Its page shows the next period and earlier issues. To automate preparation, copy the scheduling prompt to Codex and choose the time and time zone. [Series, schedules and template versions](../.agents/skills/brain-report/references/formats.md)

One-off reports go to `Reports/`. Each series gets its own folder under `Reports/Collections/`, named `Series-<series ID>` by default. To name the folder, set the `collection` field in the series file under `Settings/Formats/ReportSeries/`. Use a unique English name of up to 96 letters, digits, hyphens or underscores starting with a letter. `WeeklyReviews` is reserved for weekly reviews of closed plans. New issues use the selected folder. Previous issues keep their paths.

The report example includes a database recovery digest, a pre-trip agenda and a cedar trial report. In the 16–22 November digest the measurement took place on 19 November. The next step was agreed on 23 November. **Data as of** records how current the evidence is independently of the reporting period. Expand the sources to compare the measurement with its target. The issue links to version one of the template. Open version two to see the revised rule for numeric comparisons.

```sh
python3 examples/report_vault.py local/ReportsLab
python3 -m second_brain --vault local/ReportsLab work --port 8775
```

[Open the example reports](http://127.0.0.1:8775/#reports) · [Fact-check and edit an issue](../.agents/skills/brain-report/references/review.md)

## Weekly review

Ask Codex, **“In GanttLab, write a review for 16–22 November from the closed План недели. Save it with links to the Gantt chart and the records.”** The new issue appears in Obsidian under `Reports/Collections/WeeklyReviews/`. You can also open it from **About the plan** in the closed Gantt chart.

Each statement in **Events of the week** links to a dated entry or confirmed completion. **At closure** shows what was known about each task when the plan closed. A Gantt link selects the relevant row. A Source link opens its evidence, and Markdown links open the records in Obsidian. Set the title and grouping of future issues in `Settings/Formats/Weekly.md`. [Weekly review skill and commands](../.agents/skills/brain-weekly-review/SKILL.md)

**Snapshot · line N** opens the exact task row in a closed plan directly in the web dashboard while reading the issue. **Plan file · Cycle outcome** goes to the start of that section.

## Project activity

In **Projects and Gantt**, choose **All**, **Projects** or **Plans**. Search by title and filter by area and status. Select **Active only** to focus on current work. **Off-plan Gantt** shows projects outside plans and independent KRs on one timeline. Select a KR to see its summary, history and associated work.

**Project Gantt** shows all tasks and milestones linked to that project, including work outside any plan. **Plan Gantt** shows work selected directly for the period and work linked through OKRs (`Objective → key result → linked work items`). One work item may belong to several plans and counts once in each.

Expand **Linked plans** on a project to see how it relates to a plan. The plan can include the whole project (`Project → Plan`) or a selected task or milestone (`Project work → Plan`). When a project provides context for a KR (`Project → Key result`), choose the contributing work items separately.

In **Off-plan projects**, **Include project in plan or KR** saves plan membership and the link to the selected KR together. If the plan or KR has changed, refresh and check your selection. To include only the project in the plan, choose **Without linking to a specific KR**.

In **Plan projects** you can include a project before it has tasks, then select existing work for the Gantt chart. Removing explicit project membership keeps selected tasks and KR links. Plan membership lives in the plan card, due dates and forecasts live in each task card across all active plans, and a closed plan preserves its snapshot at closure. After editing in the browser, ask Codex to **review manual plan edits**. **About this section** in the catalog header links directly to this guide section. [Planning skill](../.agents/skills/brain-plan/references/gantt.md#project-and-its-plans)

A project may have its own start and due date before any tasks exist. **Entire project** fits the known dates. **Year** shows calendar months. Add a task or milestone directly to the project. Ask the assistant to show the whole project and then the subset in quarterly KRs. [Commands for Codex](../.agents/skills/brain-plan/references/gantt.md#project-and-its-plans)

Create an independent example with `python3 examples/project_activity_vault.py local/ProjectPractice`. Run `python3 -m second_brain --vault local/ProjectPractice work --port 8773` and open **Обновление мастерской — 2026**. The year-long project contains four work items, two linked to a quarterly KR. [Open the catalog](http://127.0.0.1:8773/#activity)

### Project summary and events

Open a project card to see current fields, a summary and the three latest events. **Full text and history** opens the complete Markdown, timeline and editor. The project Gantt chart shows the same summary and latest event above its tasks. Select the source beneath an entry to read the quote and open its original or note line. Use **Edit** on the card to save your own summary.

After renaming the only heading in a note while keeping its level and section text, a new link to a unique line still resolves the quote. An older link may lack the information to verify it. Use **Open card for review** to locate the quote in the intended section. To relink a summary, give Codex the current path, line and exact quotation, and ask it to retain the remaining sources. The previous reference stays in the summary history.

When projects have similar names, quote each exact title or alias separately. For example, `Последние события по проектам «Поставка А» и «Поставка Б»` retrieves the latest events from both cards. If they share an alias, give the full title of the intended project.

Use ordinary search for current state. Add `--history` to `search` to retrieve earlier wording. For example, `search "первая поставка" --history` searches marked history sections and quarterly project archives. Dates in an ordinary note do not by themselves put it in historical search. Use `--include-history` to search both current and historical content.

### One event across projects

Approving a sample completes formulation, makes bottle testing possible and provides material for the fragrance description. Each project gets its own entry and summary. Procurement stays unchanged. An event can change summaries alone. Project status needs separate evidence and permission.

During Inbox review the assistant chooses the originating project and lists each additional project and affected task in the `targets` of one `project_event`. Each additional project needs its own consequence and current revision; when an exact project `id` is supplied, `project_quote` is optional (needed only when resolving a project by name or alias without an ID). The assistant checks whether the mention actually implies an effect. Crossing directions requires permission in both directions, shared originals only and a live link back to the originating project in the receiving card. Use a list item with a relative Markdown link under `## Related projects` or `## Связанные проекты`.

A stale revision stops the joint event write. Review the current versions before retrying. A later `same_as` confirmation can supply more evidence and add newly affected projects. Period summaries count a verified `factId` once and retain the individual `effects` within the selected scope. Event and reporting dates are distinct. Closed reviews and older entries without verified links remain as recorded.

### Quarterly project archive

In the full card choose **Archive history**. The preview lists quarters and entry counts. After confirmation, entries over 60 days old from the journal, status history and latest events move to `Archive/ProjectHistory/`. The five newest dated entries in each section stay on the card. Undated entries and entries whose links cannot be preserved also stay. Open the quarter from the card or search with history enabled. A vault check verifies the quarterly files against the hashes stored in the project.

Codex can preview with `project-history-archive ID`. To apply, pass `--apply REVISION` using the revision from that preview. [Archive details and link verification](../.agents/skills/brain-record/SKILL.md#quarterly-project-archive)


An area without custom rules enables **Project events** and **Project event summary** by default. Ask the assistant to **process all new items**. For an unambiguous project mentioned in a meeting or conversation, the assistant can record the confirmed change with a quotation and update the summary when the evidence changes the current position. An event with an unknown date stays undated. New events can coexist with the owner’s manual summary. In **Inbox → Area rules**, enable only events or turn both options off. A saved area rule takes precedence. [Intake rules](../.agents/skills/brain-intake/references/queue.md)

Ask **“Where does Маяк stand and what has changed?”** The answer includes the current summary and recent events with source locations. Page through the full history with `project-updates ID`. Ordinary search returns the current summary. `search "Маяк" --history` includes events and previous statuses. [Card commands](../.agents/skills/brain-record/SKILL.md)

Ask **“Refresh all summaries and histories”** to review the vault in one pass. For the example run `python3 -m second_brain --vault local/ProjectUpdatesLab refresh-all`. Projects and notes retain their identity by type and ID after moving among `Directions/`, `Notes/` and `Projects/`. The command rebuilds summaries and events strictly from explicit events, processing receipts, and structured state (without extracting decisions from ordinary prose notes), records manual corrections to shared facts about people, and refreshes search. The response counts updated cards and new events and lists warnings by path. Use **process all new items** for incoming Inbox material.

To inspect the synthetic data, create a fresh example vault. Open the project **Переезд базы заказов** (Маяк) under **Projects and Gantt**. Three Inbox messages have already been processed. Each event links to its original.

```sh
python3 examples/gantt_vault.py local/ProjectUpdatesLab --project-updates
python3 -m second_brain --vault local/ProjectUpdatesLab work --port 8774
```

## Objectives and key results

In **Projects and Gantt**, filter by **With OKRs** and select a plan name to open its board. The period view shows objectives, their KRs, known checks, thresholds and initiative progress. Select the initiative count on a KR to see its work, weights, progress and contributions. **Add initiative** creates work directly under that KR. **Link task** adds existing work. Set its share with **Edit weight**. Record progress in Gantt for initiatives with positive weights. A KR with missing weights for included initiatives has no aggregate yet. Select the KR name for criteria, sources and history. The **Actions** menu lets you edit objective, KR or initiative wording. The card retains earlier wording in its history. **Full plan Gantt** opens the tree where you can expand an initiative and its milestones.

In the [plan Gantt](gantt.en.md#initiatives-and-metrics), select the count beside an initiative to see its work. A KR criterion can be displayed on the objective with several dated checkpoints. For a meeting, open the [monthly report](gantt.en.md#monthly-report), select a date and objective, review the three months and switch to presentation mode.

**KR check** shows the latest measurement of the primary metric. For a KR with criteria, it also counts how many conditions have a recorded result and how many were met. Numeric criteria compare the most recent dated measurement against the threshold. Qualitative criteria use a yes/no answer. The baseline records the starting point. Even 100% initiative progress still requires a separate check of the outcome.

During Inbox review, the assistant can [update progress](gantt.en.md#progress-on-the-timeline) from new work reported in email, meetings, chat, documents or verified screenshot text. For a KR metric, criterion or baseline, the CLI accepts a shared line of the saved original with the observed value. No intermediate note is needed. If the source changes or access to the quotation is restricted, check the measurement history.

In an open plan, follow the **KR check** link. Under **Criteria and measurements**, choose **Record measurement or check**, select the condition and enter the observation date and value. Select the supporting line of a note or project. In **Exact quotation from selected line**, retain the relevant phrase if the line describes several checks. The saved result appears on the board. Choose **Record as baseline** for the starting value of a numeric criterion. [Criteria and recording commands](../.agents/skills/brain-plan/references/okr-progress.md#is-the-result-achieved)

For objectives and KRs with a [selected result type](gantt.en.md#objective-and-kr-progress), confirmed delivery or their own metrics take precedence. Otherwise KR progress uses the weighted progress of initiatives and objective progress uses the weighted final scores of its KRs. The period total is the mean across participating objectives. **Weight in plan**, **Weight in objective** and **Weight in KR** show the share used at each level. If it differs from the original weight, both are displayed. **Edit weight** sets the base share for a KR or initiative.

**Exclude from calculation** retains the row’s progress and the reason for deferral. When the remaining weights are known and add up to a positive value, the remaining rows share 100% in proportion to their original weights. **Include in calculation** restores the row and recalculates those shares. Closed periods display their snapshots. [Defer a row in Gantt](gantt.en.md#defer-a-row-to-the-next-quarter) · [Progress rules and commands](../.agents/skills/brain-plan/references/okr-progress.md)

Use `okr-progress PLAN --details calculation` to check the full calculation. You can substitute an exact plan title via `--match`. If multiple active or closed plans share a title, choose the ID. Continue with the returned `planId` and `--offset N` using `nextOffset`. Use `rowType` and the IDs to connect objectives, KRs, tasks and criteria. The full plan also includes unlinked tasks. Reuse evidence for follow-ups about the same data and refresh after changes. The [short calculation guide](../.agents/skills/brain-plan/SKILL.md#how-to-recalculate-okr) covers weights, links and criteria in a single response. Verify the source line for a direct quotation.

Use `okr-progress PLAN --details work` for one row per KR and task, or `--details criteria` for one row per KR and criterion. Compare `summary.uniqueTasks` with `summary.links` on the work page. A shared task can contribute to two KRs. Select either `--objective` or `--result`. Check the original weight, effective weight and contribution. A readiness percentage alone cannot establish that a target was met. For a closed plan, rely on its snapshot.

For a separate practice vault run `python3 examples/okr_review_vault.py local/OKRPracticeReview`, then `python3 -m second_brain --vault local/OKRPracticeReview work --port 8772`. Example KR 1.2 begins at 11%, targets ≤5%, and has five initiatives at 50.5% weighted progress. A separate sample meeting record supports entering a new measurement and confirming warehouse participation. [Open the example board](http://127.0.0.1:8772/#okr)

To start a quarter, select an existing plan or choose **Create period plan**. Choose **Add objective**, select the area and describe the desired outcome. Attach quantitative or qualitative KRs to the objective. Enter a dated, sourced observation to record its actual value.

Link a KR to existing tasks. A task shared by two KRs has one calendar bar. Its other branch opens the same card. Filter the Gantt chart by objective, KR or work without a direct KR link. Closing the period captures criteria and checks, weights, known progress and the task tree with its dates.

If `local/OKRLab` does not exist, run `python3 examples/okr_vault.py local/OKRLab`. Open its `Home.md` in Obsidian. For the browser walkthrough, start the dashboard from the program folder.

```sh
python3 -m second_brain --vault local/OKRLab work --port 8770
```

In a new example vault open **OKR на IV квартал** and the KR **Время восстановления базы**. The Маяк meeting record for 22 November reports 18 minutes against a 15-minute target. The full Gantt chart shows work from two projects, a personal task and a task without a KR link. Earlier example vaults list unassigned KRs under **Results outside plans**. Open a KR to assign it to an objective. [Open the results](http://127.0.0.1:8770/#okr)

Ask Codex, **“In local/OKRLab, what database recovery time did Маяк achieve? Show the measurement, target and source line.”** For an untouched copy run `python3 examples/okr_vault.py local/OKRPractice`. [Read and write commands](../.agents/skills/brain-plan/references/okr.md) · [Example generator](../examples/okr_vault.py)

## Add material to Inbox

Open **Inbox → Materials**, paste your text, optionally enter a title, then choose **Save text** or press `Ctrl+Enter` or `⌘Enter`. Use **Choose files** or drag documents and images into the form. Paste a screenshot with `⌘V` or `Ctrl+V`. The receipt gives its exact vault path. [Open Inbox](http://127.0.0.1:8766/#inbox)

Search by filename or choose **To review**, **Reviewed** or **Attachments**. Material with lines still awaiting review stays under **To review**. Open **Questions for the owner** for clarifications and skill or glossary proposals. If you visit that tab or **Area rules** and return to **Materials**, the form keeps the title and text you typed.

When two existing records disagree, open **Inbox → Questions for the owner**. In **Card review**, follow the two titles to the quoted lines. You can defer and resume the question or close it without changes. To request an edit, choose **Action for the next review** and specify the exact value. The default saves only the answer. You can correct it before review.

Ask **“Process everything new in my Inbox”** even when there are no new files. The assistant checks both sources, then makes the selected edit or returns the question for clarification. Open **Completed questions** for the history and result. If the records change or become unavailable, earlier quotes and answers are hidden. Add **“and review my Gantt edits”** to include the separate Gantt queue.

For a long meeting, try **“Review the whole transcript in large blocks.”** The assistant can change the number of lines between blocks. The default is up to 40 lines per block. If the requested block exceeds the response budget, the command returns the part that fits. After saving, the assistant continues from the first unreviewed line without asking you to approve the block size.

Ask your assistant to review related tasks, projects, key results and plans when processing Inbox. It checks which cards a decision affects and proposes a summary for each that needs one. Review updates the history of linked work automatically. A meeting heading dated `2026-12-14` can establish the date of a decision made in that meeting. An earlier incident discussed there needs its own evidence. Check the undated count alongside any weekly results.

Ask **“What happened this week?”** and **“What did we hear about this week?”** separately. An event in December may first be reported in January. Each date needs its own evidence. Ask the assistant to split a combined entry into individual facts. The original stays in the full history and only the individual facts count in period results. For a missed phrase on a previously reviewed line, ask the assistant to check the exact excerpt against existing facts before adding anything.

If a speaker says “we agreed on the volume yesterday” at a meeting on 1 January 2027, the assistant can verify the decision date as `2026-12-31`. Ask to see both the statement and the dated heading. A key result in another direction can receive a history entry and a summary update when its context links to the source project and both directions allow the change.

Open **Inbox → Inbox history** to inspect processed sources. Ask “Preview which dates, authors, links, and legacy open `triage` items can be recovered from processed material. Leave the records unchanged.” Check the [preview and exceptions](../.agents/skills/brain-intake/references/queue.md#recovering-processed-items). After applying a correction, keep its request ID and receipt revision to undo it. A later edit to an affected card will trigger a conflict.

Text is saved as Markdown. Files retain their original format. A different file with the same name receives a numbered filename. If previously processed content is uploaded again, the receipt identifies its saved original. The dashboard accepts up to 1 MiB per pasted text and 32 MiB per file. Items wait for **process all new items** in Codex. You can also ask Codex to capture the material using `inbox-text` (stdin, optional `--title`) or `inbox-file "path to file"`.

After processing, the file moves to `Archive/Inbox/` with its original name and subfolder structure. A generated attachment transcript is named `Transcript <SHA>.md` directly under that archive folder to preserve its link. Different content with the same name receives distinct archive paths. Open questions and unprocessed lines keep the file in Inbox. Re-uploading completed material through the dashboard or Codex returns the original’s path, even if it was renamed. Matching uses the SHA-256 of the content.

`inbox-archive` previews matches for files processed before an update or copied directly into Inbox. `inbox-archive --apply` moves them after checking originals and receipts. The intake skill includes this reconciliation when you ask to process all new items.

## Save the outcome of an AI conversation

At the end of a conversation, name the vault and ask **“Save this to Inbox.”** For part of a long discussion specify a topic or message, such as **“Save only the comparison of samples A and B and my decision to assess them again.”** In a client with local CLI access you can also invoke `$brain-chat-intake` explicitly. [Skill instructions](../.agents/skills/brain-chat-intake/SKILL.md) · [macOS setup](macos-setup.md)

Inbox receives one Markdown note identifying who observed, proposed or decided what. Your statement that sample B retained a dry woody note after an hour is an observation. An AI suggestion to compare samples tomorrow remains a suggestion. If you then say you will compare them on blotters tomorrow, your statement supports a next step. The response links to the file. Later ask **“Process all new items”** to distribute confirmed material to cards.

From another app, paste the excerpt with speaker labels or attach a readable chat export to a vault-connected chat. Ask **“Save the outcome of this discussion to Inbox.”** In an app without vault access, ask for a Markdown note identifying your question, the outcome, your decisions, the AI’s suggestions, open questions and short quotations attributed to each speaker. Copy it into the dashboard’s Inbox text field and choose **Save text**.

## Process a meeting and open a person’s card

In WorkshopVault, Дарья Миронова handles print proofs in **Городская типография** and records the sound route in **Полевые записи**. Open her card and compare the two roles with lines 5 and 6 of the same meeting. [People](http://127.0.0.1:8766/#people) · [Sample meeting record](../examples/meeting.md)

If you open the people directory and return in the same tab, the review form retains your selected lines, person and wording. If the material changed, verify those excerpts against the new version before saving.

The first meeting has been processed. For practice open `Сверка перед выездом.md`, select Дарья’s existing card and the area **Полевые записи**. Save the exact phrase from line 5 about the recording location as a shared fact. Correct the wording in the person card and inspect its history. Its source still opens the original quotation. [Inbox](http://127.0.0.1:8766/#inbox)

Codex can read the same data. Run these commands from the program directory.

```sh
python3 -m second_brain --vault local/WorkshopVault inbox
python3 -m second_brain --vault local/WorkshopVault inbox-read "Inbox/Сверка перед выездом.md" --start 5 --limit 1
python3 -m second_brain --vault local/WorkshopVault people --match "Дарья Миронова"
```

To confirm, use `inbox-process` with the revision you read, the person ID and selected lines. `person ID --history` shows earlier wording, `evidence ID FACT_ID` reads the original quotation and `person-correct` saves a correction against the revision. [Processing example](../.agents/skills/brain-intake/SKILL.md) · [Person-card commands](../.agents/skills/brain-person/SKILL.md)

Processing a text meeting stores an exact copy under `Sources/Originals` and links to confirmed lines and cards under `Sources/Processed`. When review completes, the original filename moves to `Archive/Inbox/`. The next pass also archives previously completed items. The SHA-256 of the content prevents a rename from creating duplicate work. The manual form defaults to **Leave remaining lines for Codex**. Saving even a few words from a line as a personal fact marks that entire line as processed. Other substantive lines, including decisions in Markdown headings, remain queued. Choose **Finish processing this item** if you have reviewed everything. Use `--remaining queue` or `--remaining finish` with `inbox-process`. Omitting the flag finishes the item. Saving a fact again keeps a previously completed review complete.

Work views show shared facts. Open personal observations explicitly on the person card or with `person ID --personal`. A shared link shows only the permitted quotation, even when the same line contains a personal detail. During review the vault owner can open the full original separately. These are reading modes inside one local vault whose owner can access the files in Obsidian.

## Me and my team

For a directory-only check, use `people --match "Name"` and `person ID`. A broader `person-review ID` also examines project events and work. Continue with `person-review ID --offset N` using the returned `nextOffset`. Check `coverage` for missing evidence and date conflicts. A name match alone cannot establish assignment. Zero matches leave availability unknown.

Open **People**, create a group or org unit, and add members from the directory. Your close circle and direct team live in the `People/` root, while wider company colleagues live in `People/Directory/` (`placement: directory`). One person can belong to several groups; changing units updates membership links without moving the person’s file. Each person card shows their groups, org path, manager, and reporting chain, while each unit card shows its parent unit, leads, sub-units, and members.

Under the pinned **Me and my team** block, choose your person card and the group you mean by “my team.” Change or clear each choice independently. Membership history lives on the group card, and owner/team selections are recorded in `Settings/Owner.md`. For questions about you or your team, the assistant calls `owner-context --limit 20`, checks explicit membership and reads further pages as needed. Only dedicated commands may access these records. The dashboard provides a collapsible org tree with live search and scope switches (**My team**, **Full directory**, **Archived**). [Open People](http://127.0.0.1:8770/#people)

Ask your assistant, **“Who on my team should I contact about the Маяк cutover test, and why?”**, **“Show the company org tree”** (`org-tree`), or **“Show the reporting and escalation chain for this unit”** (`org-chain ID`). To update your organization, provide a table. `org-sync` previews a plan and checks namesakes and cycles. Once confirmed, run it again with the same input and `--apply PLAN_HASH` using the returned `planHash`. Existing cards, verified facts and personal observations are preserved. To try it with fictional people run `python3 examples/inbox_vault.py local/PeoplePractice --teams` and name that vault in your question. [People and group commands](../.agents/skills/brain-person/references/teams.md) · [Org structure and `org-sync`](../.agents/skills/brain-person/references/org-structure.md)

## Process all new items

Ask Codex to **process all new items**. Name the vault if the workspace contains several, for example `local/InboxLab`. The queue includes `Inbox/` and its subfolders. The assistant reads UTF-8 Markdown and TXT line by line. With image-reading support, it can create a transcript of a readable screenshot and process the transcript under the same rules. The transcript links to the original attachment. Unreadable or ambiguous content becomes a question for the owner.

The default rule supports events and summaries in a new area. In **Inbox → Area rules**, choose which project fields to update, how to classify personal and shared facts, and whether zero readiness without start evidence is explicitly permitted (`allow_zero_without_data`). Custom rules are Markdown in `Settings/Intake/`. Explicit review questions appear in **Questions for the owner** (`owner_question`), while technical step stops (including retryable `source_pending` when an overlapping action or window is still open, and non-retryable `source_restricted` without revealing private text) appear separately in **Technical checks** (`technical`). [Inbox](http://127.0.0.1:8766/#inbox)

Each confirmed change links to its card and a line in the unchanged original. A clarification question also identifies a specific line. Answer in the dashboard or ask Codex to supply the clarification. While review is pending, **Correct clarification** lets you amend it. The receipt retains both responses. Ask to process new items again. Confirmed parts of the document are retained. The content identifies the same material after a rename.

To practise, generate a fresh vault with three configured areas. Four incoming files cover two IT projects, a personal agreement, a fragrance series and a due date with no project named. The generator needs an unused directory. [Example generator](../examples/inbox_vault.py)

```sh
python3 examples/inbox_vault.py local/InboxPractice
python3 -m second_brain --vault local/InboxPractice work --port 8768
```

Ask Codex to process `local/InboxPractice`. Inspect the [overview](http://127.0.0.1:8768/#overview), [people cards](http://127.0.0.1:8768/#people) and [owner questions](http://127.0.0.1:8768/#inbox?view=triage). In this example you can explain that the due date belongs to Маяк and see the project date change after the next pass.

## Check the vault

Ask Codex to **check the vault**, naming its folder. In **Overview**, choose **Run check** or **Check vault**. You can also find the command with **Search**. Each issue includes a reason and path. Text issues also include a line number. Subsequent pages show findings from the same scan, along with its completion time. After a manual correction, choose **Check again**.

```sh
python3 -m second_brain --vault local/InboxPractice check --snapshot new --limit 5
```

For the next page, substitute the returned ID in `check --snapshot ID --limit 5 --offset 5`. For a one-time check of the current files, run `check`.

After each saved Inbox review, the system checks the processing record and archived original, including an attachment. After processing a non-empty queue, Codex also runs a full vault check. It looks for duplicate IDs, broken record links, invalid area rules, changed quotations, altered originals, and mismatches or sync-conflict copies in `Settings/State/` and `Archive/State/` (the `sync` summary: `conflicts`, `damaged`, `orphans`, `drift`, `uncertain` warnings, and `complete` coverage). In **Needs attention**, the “Everything looks calm” state is shown only when a complete snapshot with zero issues exists (`lastCheck.sync.complete`). The check reads vault data. It reports its scope and issue count separately from write receipts and owner questions. [Interpret the result](../.agents/skills/brain-vault/SKILL.md#check-the-vault) · [Check options and scope](vault-check.en.md)

## Operation log, drafts and external scheduling

### Local operation log and undo

Supported multi-file changes — cascade closure (`close-cascade`) and committed draft batches — store an operation receipt (`op_id`) and pre-change bytes in a private local database `operations.sqlite3` outside the vault and cloud-sync folders (with owner-only permissions). A temporary one-time receipt marker `Settings/State/op_receipts/<nonce>.json` links the vault publish transaction to the log and stays excluded from search and card counts.

- **Inspection:** `ops list` and `ops show <op_id> [--diff]` show operation history and paged diffs strictly in `personal=false` mode. Private `People/` and `Settings/Owner.md` details are hidden and accessible only to the owner in the authorized dashboard (`#ops`).
- **Undo and redo (`ops undo`):** preview first with `ops undo <op_id>` (`canUndo`, `previewRevision`, `conflicts`, `originalPreserved`), then apply with `ops undo <op_id> --apply <previewRevision> --request-id <ID>`. There is no `--force` flag — conflicts (external edits, new incoming links, new open subtasks, KR measurements, or a closed plan) block undo without partial writes. To reapply an undone change, run `ops undo` on the confirmed undo operation ID (`ops.undo`).
- **Preserved originals:** undoing an Inbox batch leaves `Sources/Originals/<sha>` intact (`originalPreserved=true`) while rolling back `Sources/Processed/`, `Sources/Arrivals/`, `Settings/State/receipts/`, and `Settings/State/history_links/` alongside restoring the file in `Inbox/` so `check` reports zero `state.orphan` issues.
- **Recovery and maintenance:** `ops recover [--apply]` finishes proven transitions after an interruption, while `INCOMPLETE` incidents require explicit owner resolution (`--resolution keep_current --incident-id <ID> --apply <previewRevision>` or in the dashboard). `ops detach [--apply]` archives an old local history database after restoring a vault backup into the same folder; `ops gc [--apply <previewRevision>]` safely prunes old full versions outside the protected window and active undo chains. [Vault skill details](../.agents/skills/brain-vault/SKILL.md#local-operation-log-and-recovery) · [Cascade closure and undo](../.agents/skills/brain-plan/references/cycles.md#acceptance-cancellation-and-cascade-close)

### Transactional drafts

Multi-step preparation of weekly reviews and Inbox batches can be staged in an isolated transactional draft (`open` → `validated` / `conflicted` → `committing` → `committed` or `discarded`) without modifying cards, `Reports/`, live chunk sessions, or the search index until the owner confirms:

1. **Create:** `draft create --scenario weekly-review` (closed-plan weekly review) or `draft create --scenario inbox-batch` (windowed processing of a single text `Inbox/*.md`) creates a draft at `generation=0` with default `approvalMode=owner_review`.
2. **Stage generations:** use `weekly-review <plan_id> --save --draft-id ID --generation N` for weekly reviews, or sequential `inbox-prepare-chunk --draft-id ID --generation N` and `inbox-apply-chunk --draft-id ID --generation N` windows for Inbox (later windows see earlier staged edits while live files and sessions stay untouched).
3. **Inspect and validate:** `draft list`, `draft show <id>`, `draft diff <id>`, and `draft validate <id> [--read-only]` verify schema, links, evidence lines, and base revisions. Discard unwanted drafts with `draft discard <id> --review-revision REV` or clean up old finished drafts with `draft prune`.
4. **Owner confirmation (`owner_review_required`):** in default `owner_review` mode, CLI and MCP `draft commit` calls are refused with `owner_review_required` even with `--confirm`. The owner reviews the diff, warnings, and sources in the authorized local dashboard (`#drafts`) and commits using the session-bound `reviewRevision`. (CLI `draft commit` is permitted only for drafts created interactively with `--approval-mode interactive` when `Settings/Drafts.md` explicitly sets `allow_interactive: true`.) [Weekly review drafts](../.agents/skills/brain-weekly-review/SKILL.md#isolated-draft-and-owner-confirmation) · [Inbox draft batches](../.agents/skills/brain-intake/references/queue.md#isolated-inbox-batch-and-nightly-schedule)

### External scheduling and local_only policy

`second-brain` has no built-in background daemon and never installs schedules automatically on upgrade. Automated preparation is triggered only by an external scheduler configured by the owner (such as `launchd` on macOS, see [macOS setup](macos-setup.md#scheduled-jobs-with-launchd)) calling `schedule-run --job <job> [--dry-run]`:

- `health-check` — runs `check --snapshot new`, writes only the local snapshot and a safe status summary (exits 1 on `issues` or `incomplete`).
- `weekly-review` — prepares a weekly review draft for the configured closed plan in `owner_review` mode with deduplication via `job_key` and waits for owner approval in the dashboard (never closes active plans automatically).
- `nightly-inbox` — stages per-source `inbox_batch` drafts in `owner_review` mode (returns `no_work` when the queue is empty).
- **`egress` `local_only` fail-closed default:** by default (`local_only`, without explicit owner egress permission), `nightly-inbox` runs deterministically offline — it registers arrivals, deduplicates by SHA-256, and surfaces unprocessed files in **Needs attention** with **0 bytes** sent to any external LLM. Sending to an external LLM requires an explicit owner opt-in in settings and always enforces `personal=false` with local privacy filtering before building external context.

## Try the command line

Run these from the source checkout (or using the installed `second-brain` command). The commands use Python 3.9+ with SQLite FTS5 and the Python standard library.

```sh
python3 examples/working_vault.py "local/My Examples"
python3 -m second_brain --vault "local/My Examples" install-skills --lang en
python3 -m second_brain --vault "local/My Examples" search "Меридиан" --brief
```

Open `Home.md` in the new vault to browse the example areas. `search` includes a path and line numbers. To inspect an exact match, pass the path and range from your result to `read`, for example:

```sh
python3 -m second_brain --vault "local/My Examples" read "Projects/Выпуск атласа маршрутов.md" 1 24 --numbered
```

In a fresh chat with local CLI access, name the vault, ask about its records, verify the passage with `read PATH START END --numbered`, and cite the file and line numbers. Use a new path for another clean set of examples.

## Add your own topic

The same operations work in an example vault or your own empty folder. From the project root:

```sh
python3 -m second_brain --vault "local/My Vault" init --lang en --with-skills
python3 -m second_brain --vault "local/My Vault" create direction "Astronomy"
```

Replace `DIRECTION_ID` below with the `id` returned when the area was created.

```sh
python3 -m second_brain --vault "local/My Vault" create note "First observation" --direction DIRECTION_ID --body "I took the lunar filter."
python3 -m second_brain --vault "local/My Vault" search "lunar filter" --brief --limit 3
```

Use the `project` type to create a project. Add `--alias` for another name you use. `list --direction DIRECTION_ID` lists the area’s records. A standalone note can omit the area. An assistant can perform the same steps when asked to create an astronomy area and record your first observation.

For a simple fact, cite the matching line using `path` and `start` if it gives a complete, unambiguous answer. For exact quotations, missing context or `text` in `truncatedFields`, open the relevant range with `read PATH START END`.

To append a paragraph to an ordinary note, get `revision` from `show ID --brief`. Send just the new paragraph on one line with `update ID --revision REVISION --append "The tickets are in the green folder."`. The receipt includes the line number (`line`) and current revision. If `changed=false`, the exact line already exists. An outdated revision causes a conflict. Check the latest edits before retrying. Examples inside fenced code and hidden comments do not count as existing text. For environments and analyses follow [the dedicated instructions](../.agents/skills/brain-record/references/environment.md).

To edit existing text, first use `show ID`. Preserve manual edits and submit the full revised text with `update ID --revision REVISION --body "New full text"`. Creating a note or replacing its body returns `revision` and `bodyMatches`. A value of `true` confirms the text matches, allowing for line endings. On `false`, read the note again. A repeated creation request may find a note that has since been edited.

An assistant can read an explicitly identified, unrestricted plain-text document outside managed areas in full. At the owner's request, it can create a standalone draft in the top-level `Drafts/` folder. These drafts stay outside search, plans and reports. To save one as a note, follow [brain-record](../.agents/skills/brain-record/SKILL.md). Keep cards, Inbox, sources and archives behind the CLI. People and owner context require the [people commands](../.agents/skills/brain-person/SKILL.md).

Search includes cards with IDs in `Directions`, `Notes` and `Projects`, and confirmed shared facts from people cards. `--include-history` adds quarterly archives referenced by projects. The index lives in `.second-brain/` within the vault. Rebuild it with `rebuild`.

## Documents

- [Implementation roadmap](../ROADMAP.md) (Russian). Deliverables and acceptance criteria.
- [Automated tests](../tests/). Reproducible CLI, vault and interface scenarios.
- [Instructions for agents working on this project](../AGENTS.md).
- [Product concept and design](concept.en.md).
- [Entities and vault folders](entities-and-folders.en.md).
- [macOS setup](macos-setup.md).
- [Example data](../examples/). Vault generators with fictional records.

## Source and release status

The [slava8519/silver-system repository](https://github.com/slava8519/silver-system) contains the source, skills, tests and example vault generators under the [MIT license](../LICENSE).

The Python package supplies the CLI, dashboard and skills. Install Gateway separately for external MCP sources. The separate ZIP installer can install skills or handle an upgrade from an older `.runtime/` vault. The open-alpha roadmap includes clean installations on macOS and Windows and restoring a backup. [Install from ZIP](../README.md#install-from-zip) · [Acceptance criteria (Russian)](../ROADMAP.md#порядок-поставок)

## User vault folders

`Inbox`, `Directions`, `Notes`, `People`, `Projects`, `Tasks`, `Plans`, `Reports`, `Sources`, `Archive`, `Settings`.

`init` creates the directory structure and start pages. Environments and saved analyses live in `Notes/`. Keep `Settings/State/` when backing up projects, tasks, plans and reports. [Entity map](entities-and-folders.en.md)

## Project tests

Run these checks at the repository root with Python 3.9+, Node.js 22+ and Chrome or Chromium. [Code quality and test requirements](../CONTRIBUTING.md)

```sh
PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v
PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs
```
