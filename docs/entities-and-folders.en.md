---
type: doc
schema_version: 1
updated: 2026-12-21
status: active
---

# Entities and vault folders

[Русский](entities-and-folders.md) · English

Run `init` to create the basic structure. Additional folders and state files appear as you use the corresponding features. Keep the whole vault, including hidden settings and attachments, when moving or backing it up.

| Entity | Location in a new vault | What it records |
|---|---|---|
| Unprocessed item | `Inbox/` | Material waiting for review. |
| Processed Inbox item | `Archive/Inbox/` | The file under its familiar name after processing (optionally disabled via `archive_copy: false` in `Settings/Inbox.md` when keeping only the single original is preferred). Citations point to the verified original in `Sources/Originals/`. |
| Area | `Directions/` | An ongoing area of activity and primary workspace: summary (**Коротко**), live desk items (**На столе**, mixing managed entries and manual Obsidian bullets), recent events (**Последнее**) with monthly rolling archives in `Archive/DirectionHistory/`, optional `next_step`, and relationships. |
| Knowledge, idea, or decision | `Notes/` | A piece of information worth keeping on its own, whether or not it relates to a task or project. |
| [Digital environment](guide.en.md#environments-in-the-dashboard) | `Notes/` | A note marked `environment/v1` with scope, objects, source keys and optional links to projects by ID. Test and production use separate cards. Store credentials outside the vault. |
| Saved analysis | `Notes/` | A note marked `analysis/v1` linked to one environment by ID. It contains the question, conclusion, evidence, limitations and next check. |
| Person (close circle) | `People/` | One person (owner, direct team, close circle): roles, contacts, focus, `status`, optional manager (`## Руководитель`), verified facts, and observations. |
| People directory | `People/Directory/` | Compact cards for wider company colleagues (`placement: directory`) without empty PerfRew or personal sections. Changing teams updates group links without moving the file. |
| Group / org unit | `People/Groups/` | A team, department, division, family, or other group with its own ID, optional `group_kind`, `status`, summary, parent unit, leads, and member links. |
| Owner profile | `Settings/Owner.md` | The person card and team the owner explicitly chose for questions about “me” or “my team”; a compact shared anchor (`Active Vault Owner Context`) is injected at turn 0 into MCP `instructions` and `overview --attention`. |
| Project | `Projects/` | A finite outcome, its status, and optional agreed start (`project_start`) and due (`due`) dates. The card body holds the summary and project events, with links to their sources. A project can span several plans. |
| Task or milestone | `Tasks/` | A stable ID, title, agreed due date, forecast, confirmed completion, date history, and predecessors. A separate dated readiness history distinguishes observed facts from estimates. |
| Plan or cycle | `Plans/` | The projects explicitly included in the plan, the selected work items and their hierarchy, the history of decisions to include projects and select their work, the closure date, and the recorded outcome. |
| OKR objective | `Plans/OKR/Objectives/` | A qualitative outcome for a chosen period. Its card contains stable links to the plan and area. |
| OKR key result | `Plans/OKR/` | The objective, numeric criteria with baselines and thresholds, qualitative conditions, and dated checks against sources. The card also records the key result’s weight within its objective, linked work items and their weights, and links to projects with supporting material. An older key result may still hold the objective as text until someone selects a plan. |
| Snapshot or review | `Reports/` | A sourced account of a period, with the date through which it is current. |
| Report template | `Settings/Templates/Reports/` | The intended reader, editorial rules, and Markdown structure. Each version is a separate file in the template folder. A report issue links to the version it uses. |
| Report series | `Settings/Formats/ReportSeries/` | The series name, template ID, frequency, and start of the first period. Saved issues determine which period comes next. |
| Source and processing record | `Sources/` | Originals in `Originals/` and Inbox processing results in `Processed/`, with provenance. |
| Extracted attachment text | `Sources/Extracted/` | Searchable Markdown sidecars (`*.extracted.md`) extracted from binary attachments in `Sources/Attachments/` and `Sources/Originals/` (`.pdf`, `.xlsx`, `.docx`, `.pptx`, `.key`, images) via `extract-text`. |
| Arrival date | `Sources/Arrivals/` | The first recorded date the material arrived, its Inbox path, and its SHA-256 digest. The arrival date for older material may be unknown. |
| Archive | `Archive/` | Material set aside for safekeeping. A closed plan’s snapshot stays in its original file in `Plans/`. |
| Formats and rules | `Settings/` | Personal settings, templates, and enabled features. |
| [Glossary (cards)](guide.en.md#skills--glossary) | `Settings/Glossary/` | Markdown term cards (`<uuidv4>.md`, `type: glossary_term`, `schema_version: 2`): canonical `term`, `aliases` (ASR/synonyms), definition, optional `output_form`, `question`, `sources`, and `scope` (`vault`, `direction`, `project`). Manual edits in Obsidian require review in the dashboard |
| Glossary (state) | `Settings/State/preferences/glossary/` | Machine-managed JSON state: `control.json` (`enabled` and `proposals` switches, queue settings `inboxMinSources`, `proposedTtlDays`, `autoArchiveExpired`, `allowAgentRejectProposed`, `generation`, `members`, `proposalsQueue`, `receipts`, forgotten-request `gone` markers, and `seal` digest) plus per-term `<uuidv4>.json` files (`active \| proposed \| archived` status, `origin`, `visibility`, `lastSeenAt`, `archiveReason`, `digest`, `approvedDigest`, `scopeFingerprint`, and event log). Legacy P5 v1 glossary entries migrate via `glossary migrate-v1` (preview by default, `--apply --backup-dir`, `--rollback`) |
| [Situational skills (cards)](guide.en.md#situational-skills) | `Settings/Workflows/Context/` | Human-readable Markdown cards for methodologies (`Skills/<id>.md`), target bindings (`Bindings/<id>.md`), immutable approved snapshots (`Versions/<id>/<version>.md`), and chat proposals (`Proposals/<id>.md`); editable via the dashboard or Obsidian with reconciliation. |
| Situational skills (state) | `Settings/State/preferences/context/` | Machine-managed JSON state: `control.json` (autonomous `enabled` and `proposals` switches, `generation`, `members`, `receipts`, forgotten-request `gone` markers, and `seal` digest) plus per-record `<id>.json` files (lifecycle status, versions, `scopeFingerprint`, approval metadata, and event history). |
| Inbox rules | `Settings/Intake/` | Processing rules for each area. |
| Structured state | `Settings/State/` | Canonical JSON files for machine-managed state: link graphs and closed-plan snapshots (`plans`), OKR metadata (`objectives`, `key_results`), tasks and Gantt entries (`tasks`, `gantt_groups`), stream entries, audited resolutions, and history pointers (`projects`, `directions`), people facts (`people`), teams and owner profile (`teams`, `owner`), report sources (`reports`), and Inbox receipt journals (`receipts`). |
| Archived state | `Archive/State/` | JSON metadata for archived tasks (`Archive/State/tasks/`) and immutable history parts (`Archive/State/history/`: `ranges`, `originalLines`, and frozen `entries` for `Archive/ProjectHistory/` and `Archive/DirectionHistory/`). |

The vault root contains `Home.md` and `Start-Here.md`. Installing skills adds `.agents/skills/`, a manifest and client instructions. The search index in `.second-brain/` can be rebuilt. Keep `Settings/State/` and `Archive/State/` with their associated cards.

## People have their own cards

One person can work on several projects, participate in different areas, be a customer, or be someone you know socially. Keep one card for that person. “Team,” “Customers,” and “Family” can be groups, filters, or views over the same directory.

A basic card has a stable ID, a name, aliases, and relationships. Optional profile fields include `role`, `focus`, `contacts`, `status` (`active`/`inactive`), `external_id`, an explicit direct manager (`## Руководитель`), agreements, dated observations, and availability. To credit someone with a contribution, record evidence of what they did. A name and job title alone cannot establish that. Each observation identifies a date, a source, and the work it concerns.

Flat groups in `People/Groups/` are enough for small contact lists. For larger organizations, units in `People/Groups/` can form a tree (parent unit, leads, summary, `group_kind`), and broader company colleagues can live in `People/Directory/` without cluttering the `People/` root. Every card remains in one unified directory with one canonical ID.

In **People**, the owner selects their own card and team. A compact shared anchor (`Active Vault Owner Context`: owner, org path, manager, and active direct team) is delivered to the AI assistant at turn 0 when MCP connects. To answer “Who on my team should I ask?”, the assistant checks group membership and recorded facts about its members, citing the line in the group card for membership and a line in the original source for the person’s role. [Me and my team](guide.en.md#me-and-my-team)

The location depends on what you want to record.

- `People/` holds accumulated facts and interactions.
- `Directions/` links the person to an area and records their role there.
- `Projects/` records participation in specific work and the detailed status of the outcome.
- `Plans/` groups existing work by ID. Confirm availability separately before estimating capacity.
- `Reports/` holds a review for a chosen period, including a performance review (PerfRew).
- `Settings/Formats/` holds rules for one-on-ones, team observations, contacts, or reviews.

Performance reviews and evaluations are optional. A card for a personal acquaintance needs no performance metrics, recurring assessment, or corporate fields. Personal facts have their own access and search scope. Shared project search does not automatically include them.

## An ongoing area and a finite cycle

An area can continue indefinitely. For example, preparations for peak season recur every year. Each cycle has its own period, work items, and readiness criteria. The area persists from one cycle to the next.

A plan can represent a cycle by grouping existing work. Add a project when it has a distinct outcome and status of its own. A single plan is enough when a project or report would simply repeat its contents.

To move to the next cycle, follow these steps.

1. Preview the previous cycle, check its work items and dates, then confirm closure.
2. Create a new plan for the selected work from one or more areas.
3. Carry over only unfinished work you have checked is still relevant. Preserve its history and IDs.
4. Assess the new cycle’s readiness using evidence for this cycle. Last year’s results describe last year’s work.

## Views and history

Plans link to existing tasks. A task’s card supplies its agreed due date from `due`. Changing it through Codex saves the new date and adds an event to the task history. The owner chooses the names of plans and can group tasks from several areas in one plan. [Try one task in two plans across three example areas](guide.en.md#one-task-in-two-plans)

The browser Gantt chart reads the selected plan’s work items and their shared task cards. A task can record a planned start (`start`), agreed due date (`due`), forecast (`forecast`), confirmed completion date (`completed`), and the sections **Summary** and **Latest**. Open the text and evidence links in Obsidian. The task’s machine-managed data lives in `Settings/State/`. Different plans can group the same tasks in different ways. An OKR key result links to those work items by ID, and a report captures a snapshot for a period. [Gantt screens and how edits reach Codex](gantt.en.md) · [Objectives and key results](guide.en.md#objectives-and-key-results)

A card’s update date tells you when it changed. Establishing which events it covers requires evidence. Preserve the provenance of each fact in the metadata and links.
