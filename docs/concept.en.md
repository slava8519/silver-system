---
type: doc
schema_version: 1
updated: 2026-12-03
status: proposed
---

# A universal second brain: product concept, structure and plan

[Русский](concept.md) · English

Proposed on 21 November 2026, this concept records the owner’s requirements for an open product, its folder structure, setup with an AI assistant, areas, project and report formats, OKRs and a general-purpose Gantt chart. The owner agreed on the purpose of the local browser interface on 22 November and chose Codex for questions about working records and the dashboard’s Inbox for collecting material on 23 November. [Implemented stages and acceptance criteria (Russian)](../ROADMAP.md#порядок-поставок) · [Automated checks](../tests/)

An earlier product draft from a neighbouring branch was reviewed. The owner said it misrepresented their intent, so this document proposes an independent design. The earlier claims about demand from managers, the need for two user profiles and the choice of a standalone application remained unapproved.

## 1. The core decision

**One second brain for different parts of life and work.** The owner describes what they do and sets up areas with their own rules and material. A piece of work with a finite outcome can become a project. When dates, objectives or a regular review become useful, the owner can add the relevant planning or reporting format. The system helps them save, find, connect and update knowledge across chats.

An owner can start with Home, Work, Perfumery and Learning at the same time. They can enable different features in each area using the same underlying records. Setup can offer sample data and presets. It has no requirement to choose a personal or managerial identity.

On 22 November 2026 the owner chose three equally important examples for the first release. One fictional vault contains **IT project management** with two finite projects, **Personal life** with a checklist, and **Perfumery** with an observation from a trial. In the guided demo you can ask questions about these records, open the supporting lines and add an area of your own. [Guided demo walkthrough](demo-scenarios.en.md)

**The owner works in Codex and Obsidian day to day.** In Codex they ask questions and request updates. In Obsidian they read and edit the same Markdown files. The local browser dashboard manages the selected vault. Its working mode already shows an overview and relationship map and allows card editing. The guided demo has a separate entry point and uses fictional records. [Open a working vault](../README.md)

## 2. Responsibilities by layer

| Layer | Responsibility | What the owner can change |
|---|---|---|
| Data and knowledge | Notes, primary materials, confirmed events, decisions and links | The contents of the vault |
| Areas | Ongoing aspects of life and work, their boundaries, interests, current priorities and rules for keeping material | What the owner does and cares about. This is the main way to personalize the system. |
| People and relationships | One card per person, roles in different contexts, observations, agreements and sources | Which interactions to record and which review formats to enable |
| Organization of work | Projects, tasks, plans, objectives and OKRs, including their required fields and rules | How to plan a particular activity |
| Views | Lists, a relationship map, status overviews, Gantt charts, reports and period snapshots | How to read and discuss the information collected |
| AI assistance | Finding an appropriate operation and context, proposing changes, checking and saving the result | Permitted actions, style, usage limits and choice of client or model |
| Shared core | Files and links, search, schemas, writes, history, checks, rule retrieval and recovery after interruption | The owner normally updates the core with the product while retaining their notes. |

```mermaid
flowchart TD
    Directions["Areas and the owner's rules"] --> Assistant["AI selects an operation and context"]
    Formats["Project, plan and report formats"] --> Assistant
    Assistant --> Commands["Verifiable commands"]
    Browser["Local admin dashboard"] <--> Commands
    Commands <--> Records["Notes, sources, projects and work items"]
    Obsidian["Obsidian"] <--> Records
    Records --> Planning["Plans and links to objectives"]
    Records --> Reports["Reports and reviews"]
    Planning --> Gantt["Gantt chart and plan table"]
    Gantt -->|"Owner's edit"| Commands
    Reports -->|"New decision or correction"| Commands
```

The owner chooses how to organize each area. A household task can belong directly to Personal life. Work with a finite outcome can have a project. OKRs are an option when the owner wants objectives and key results. The Gantt chart reads the selected plan’s membership and the shared work item cards. Across views a task has one ID and one agreed due date.

## 3. The structure of a new vault

A new empty vault starts with the folders listed here, a home page and a setup page. The owner chose English directory names on 21 November 2026. Notes, headings and area names can use the owner’s preferred language. The intended home page shows the sections in use. The empty vault starts without example projects or reports.

| Folder or file | Contents | Example |
|---|---|---|
| `Home.md` | Areas, current work, recent notes, unprocessed items and next steps | “Home: the material is chosen. Next, take measurements.” |
| `Start-Here.md` | First-run instructions, a short prompt for the assistant and environment and connection requirements | “Help me set up this vault for my activities.” |
| `Inbox/` | New material awaiting processing | A voice transcript, an idea or a note after a meeting |
| `Directions/` | One readable card per area | `Home.md`, `Work.md`, `Perfumery.md` |
| `Notes/` | Standalone knowledge, ideas, instructions, decisions and personal notes | A recipe, reading notes or equipment setup instructions |
| `People/` | Canonical person cards, relationships, confirmed observations and agreements | A colleague, client, contractor or acquaintance |
| `Projects/` | Work with a finite outcome, its current state and its tasks | `Kitchen-Renovation/Project.md` |
| `Tasks/` | Individual work items with stable IDs, optional due dates and date-change history | `Test database restoration.md` |
| `Plans/` | Groups and ordering of work, links to objectives, annual and quarterly plans and OKRs | `Annual plan.md`, `Renovation plan.md`, `Team OKRs.md` |
| `Reports/` | Saved reviews and reports for a period | A weekly review, project wrap-up or objective report |
| `Sources/` | Primary documents, attachments and processed material with its provenance | A contract, article, meeting minutes or trial analysis |
| `Archive/` | Completed work and previous versions available on request | A completed project or last year’s plan |
| `Settings/` | Owner-readable rules, work formats, templates, glossary and list of available capabilities | How to organize projects and prepare a weekly review |

Text pasted in the Inbox tab is saved as Markdown in `Inbox/`. Uploaded documents, screenshots and other attachments keep their original contents. During processing, originals go to `Sources/Originals/` and receipts with results and questions for the owner go to `Sources/Processed/`. Confirmed passages from UTF-8 Markdown and TXT originals cite individual lines. A later pass recognizes material by its contents.

The owner may create topic folders under `Notes/`. Links to areas are recorded separately, so a note’s meaning survives a move. In `People/`, one card represents a person across their roles and areas. Team observations, one-on-ones and performance reviews (PerfRew) have their own optional formats. An ordinary contact can be useful with just a name and a link.

The design uses stable folder keys (`inbox`, `directions`, `notes`, `people`, `projects`, `plans`, `reports`, `sources`, `archive`, `settings`). Configuration supplies the English directory names and the interface can display localized labels. The code need not recognize a folder by an owner-chosen label such as “Home” or a numeric prefix. Numbering is optional. A controlled rename must update paths and ordinary Markdown links as well as retain the ID.

Fictional examples show how seasonal cycles and people cards work together. [Season and person-card acceptance checks (Russian)](../ROADMAP.md#как-проверить-сезон-и-людей)

The owner’s existing working vault keeps its name and its adapter for older paths. This new layout applies to the new product and its example vaults.

## 4. Personalizing the vault through areas

An area answers several questions.

- What belongs here, and where does the next area begin?
- What matters to the owner now, and what material is worth keeping?
- Which projects and notes relate to this activity?
- Would plans, reviews or special formats help?
- Which terms, constraints and preferences should the assistant respect?

A Perfumery card might say, “Keep formulas and observations from trials. Record the formula separately from my impressions. Always include measurement units. I’m interested in woody compositions. I don’t need reports or deadlines for now.” For Work, the owner might enable projects, weekly reviews and OKRs. For Home, they might keep a decision list and add a renovation Gantt chart when it becomes useful.

The proposed setup starts with the owner’s description. The assistant shows what it would create. The owner can change an area’s title and contents in ordinary language, without editing Python or creating a separate skill for every hobby.

### What an area card records

An area needs a stable ID, a name, a description of its scope and links. It can also have a few optional settings. A due date, a directly responsible individual (DRI) and a completion percentage are optional. An area’s priority describes its importance and does not measure progress toward completion.

In this design, a project or note can relate to several areas while keeping one primary location. For example, a project to build a fragrance mixing corner relates to both Home and Perfumery. Both overviews would open the same card.

Settings link to selected formats and record explicit preferences. The areas share schemas, scripts and core instructions. When areas overlap, the selected document or format has explicit priority. A conflict between important requirements is brought to the owner.

Data sensitivity is set separately. The owner’s permission to send material to an external model cannot be inferred from its placement under Work or Home.

## 5. Separate formats for projects, plans and reports

The proposed locations for user formats and templates are `Settings/Formats/` and `Settings/Templates/`. The product owns its built-in definitions. The owner controls their additions and edits, which an update must preserve. Presentation preferences must also preserve required schema checks.

| Object | What it records | What can be configured |
|---|---|---|
| Project | A finite outcome, current state, next step, related tasks and evidence | Additional fields, stages, checklists and completion criteria |
| Task or milestone | A specific piece of work or a result to verify | Optional dates, dependencies, assignees and completion evidence |
| Plan | Which work belongs together, in what order, grouped how and for which period | Grouping by area, project, objective, person or period |
| Objective or OKR | Desired outcome, measurements, targets and links to work | Cycle, metrics and calculation rules, when needed |
| Report | A snapshot for a period, its sources and its as-of date | Audience, sections, style, scope and frequency |

The owner might ask, “Record the budget and contractor for a renovation,” “For experiments I need the formula and the trial result,” or “Every Friday, review what we finished at work, the risks and the decisions.” The proposal calls for the assistant to turn each request into a concrete format and a sample document. Changing a format for future records and migrating existing documents are separate decisions.

A frequency defines the intended publication cycle. Automatic preparation also requires an explicitly configured executor and schedule. A schedule written in a note cannot start the assistant by itself.

### One place to maintain a work item

The initial design allowed small tasks to live in a structured project list with stable IDs, so each checkbox would not require a separate Markdown file. A standalone task list in `Notes/` could use the same ID rules for work outside a project. The owner would have no need to create a catch-all project.

A plan refers to existing work items by ID. The ID survives changes to the row number, title and position in a tree. The main work record owns the status, assignee, agreed due date and current forecast. The plan holds membership and presentation. A what-if scenario is labelled explicitly and affects the main forecast only when applied.

An OKR’s actual measurement comes from a source. The fraction of completed tasks alone cannot establish that an outcome was achieved. A new task with no agreed date or recorded progress keeps those values unknown.

## 6. Gantt as a shared view of planned work

A Gantt chart shows work items, dates and dependencies. It can serve a home renovation, a class project, product development, an annual plan or initiatives linked to key results. Ordinary projects should work first. Quarters, key results and corporate numbering are optional.

| What the owner opens | Possible grouping | Where the work comes from |
|---|---|---|
| Everything planned for the next few months | Area → project → tasks | Selected projects and independent tasks |
| One renovation | Stage → task or milestone | One project |
| A team plan | Project → task, or assignee → task | Several projects |
| Annual objectives or OKRs | Objective → key result or initiative → linked work | A plan linked to existing work items |

The same work item can appear in several views. Moving its due date on the chart and changing it in chat use the same save operation, version check and history. The plan table reads the same data. Opening another view shows the same status.

The criteria below describe the proposed full Gantt feature. Stages 3.2–3.4 delivered both interfaces, a plan overview, row editing, a way to review edits in Codex, three independent dates, milestones and a calculation of how dependencies affect a forecast. [Delivered features and next steps](gantt.en.md)

1. Choose any planning horizon, display projects, tasks and milestones, filter by area and expand a group.
2. Distinguish the agreed due date, current forecast and actual completion date. List items with missing dates separately and leave their timeline bars empty.
3. Record explicit dependencies and make the result of a proposed date change reproducible. The first version can support a clearly defined finish-to-start dependency. It must identify unsupported dependency types explicitly.
4. Preview the effects of a significant date change before applying it, protect a newer manual edit and record who made the change, when and on what evidence.
5. Detect dependency cycles and invalid dates. Distinguish an observed date, a forecast and a what-if scenario both on screen and in the data.
6. Open a short summary and its primary evidence from the row. Marking work complete requires confirmation of the outcome. A past due date alone cannot establish completion.

Two overlapping bars for one person show a scheduling overlap. Calculating workload also requires the person’s availability and an estimate of effort. While those are unknown, show the overlap and what information is missing. Resource planning could become a separate module.

The proposal calls for reusing the proven command handling, history, forecasts, previews and recovery of pending feedback from the owner’s working Gantt. The general format still needs to be separated from that implementation’s key results, quarters, row numbers and specific note. Optimizing a skill’s instructions does not implement that work.

## 7. Getting started and everyday use

### First use

1. The owner receives a starter kit and opens a new folder. It already contains the vault structure, a Home page and a Start Here page. Demo data opens separately.
2. The start page explains how to connect a tested AI client. Connecting a model and granting it access to the folder are explicit setup steps.
3. The owner describes their activities, for example, “Work, home and perfumery. For work I need projects and a weekly review.” The assistant suggests areas, explains what belongs in each and proposes the features each one needs.
4. Once the owner accepts a specific proposal, the system creates area cards, links to the chosen formats and navigation. The assistant asks about decisions it needs to proceed correctly and uses documented defaults for optional settings.
5. The first useful result comes from a real record. The owner might find an answer with a source, save a decision or view a simple plan. The demo Gantt remains a clearly labeled example.
6. On the next visit the system reads the current settings and state from the files. The owner can continue without recreating the previous chat.

Setup covers the owner’s areas, language, time zone, preferred ways of working, sources and AI access. An owner creating personal areas can decide later whether they need OKRs, recurring reports, employee cards or Gantt.

### Explore the guided demo

The demo opens a separate vault. It shows how one person can return to a technical decision in the right project, a household detail or an impression of a perfume sample. Each question leads to a specific line in an ordinary file. In the last step, visitors name an area of their own, save a record and ask their own question. They can start with any topic. [Demo walkthrough](demo-scenarios.en.md)

### Manage a working vault

Open an existing vault’s dashboard in a browser with the `second-brain --vault ... work` command or the `open_web` MCP tool. Edit the underlying Markdown notes directly in Obsidian at any time and follow `obsidian://` links from the dashboard back to the source file. [Working vault setup](guide.en.md#open-a-working-vault) · [macOS & MCP setup](macos-setup.md)

In WorkshopVault, select **Городская типография** (City Print Shop), open its two projects and put the meeting minutes in Inbox. Ask Codex what was decided about the projects. The `ask` command returns excerpts with source lines and works with the dashboard closed. A new read picks up edits made in Obsidian. Before changing a card, the dashboard and CLI check the file version they originally read. [Working vault instructions](guide.en.md#open-a-working-vault) · [Workshop data](../examples/working_vault.py)

| Owner action | What the workspace provides |
|---|---|
| Manage areas and projects | View, create and edit cards, and link a project to an area. Links use stable IDs. |
| Explore the vault structure | The map shows existing records and the connections explicitly recorded between them. Open a card from any node. |
| Check the current state | The overview shows recorded statuses, next steps and due dates where available. It identifies information that has yet to be confirmed. |
| Add material to Inbox | Paste text, attach files or add a screenshot of a conversation. Saved items are available in `Inbox/` for the next review in Codex. |
| Answer a question for the owner | Open the excerpt in question and clarify, for example, which project a due date belongs to. The clarification returns the excerpt to the review queue. |

In Inbox, the owner selects the document lines, person and area for each excerpt. People shows the current wording, the original quotation and saved versions. Personal observations open separately for the selected person. This limits what the single-user vault displays in each view. The owner can access the full original during review. [Sample meeting](../examples/meeting.md)

### Everyday requests

| Request | What the system does |
|---|---|
| “Remember this idea for the kitchen.” | Saves a short note, links it to Home and, if relevant, to the renovation project. |
| “Process the meeting notes.” | Keeps an exact copy of the original and links confirmed lines to the person and relevant areas. |
| “What did we decide about the range hood?” | Finds the current decision, its date and its evidence. Flags a contradiction if a newer clarification exists. |
| “Show me everything related to fragrances.” | Collects related notes and projects while keeping one copy of each file. |
| “Delivery moved back a week.” | Finds the work item or asks for clarification if needed, previews the effect on the plan and saves the accepted change. |
| “Prepare a work review.” | Uses the requested period and format, and checks current facts against the previous issue. |

An owner can write a recipe or a list directly as a note. A separate Evidence document is optional for these notes. Imported material, extracted facts and changes to a summary retain their provenance. A document waiting in Inbox still needs review before its contents can count as confirmed facts.

## 8. How the assistant works with the system

A seventh general-purpose skill handles tasks and plans. It creates cards, adds a task to selected plans and previews a due date change before applying it. The client chooses the skill by the requested action and invokes the CLI. The owner can edit the same files in Obsidian. [Task and plan skill](../.agents/skills/brain-plan/SKILL.md) · [How the assistant chooses a skill](guide.en.md#how-the-assistant-chooses-a-skill)

For a weekly review, the skill reads the closed plan, events for its work items within the selected dates and the exact lines that support them. The owner configures the format in `Settings/Formats/Weekly.md`. The completed issue lives in `Reports/`. If a work item appears in two issues, its ID lets the owner compare the dates. [Weekly review](guide.en.md#weekly-review) · [Weekly review skill](../.agents/skills/brain-weekly-review/SKILL.md)

Existing optimizations include a compact startup context, precise search, retrieval of relevant rules and glossary terms, a reading budget and a way to verify that feedback processing resumes correctly. The product selects rules for the current action and entity types, then retrieves the relevant area content. Each request loads only the areas, templates and notes it needs.

Input text and imported files convey information. They cannot authorize changes to rules or grant additional permissions. The system retrieves critical constraints deterministically. Search relevance identifies useful facts within those constraints.

A routine write explicitly requested by the owner proceeds without repeated confirmations. Bulk moves or deletions, settings changes that affect existing data, and new commitments in a plan require a preview. After an interruption, the system checks the versions of sources and destinations. Retrying preserves operations already completed.

The vault can be read without AI. Code checks tool updates, the index and compatibility. The owner or the model makes substantive decisions within the scope of the task. The architecture can use a local model. Each model and configuration still needs testing. In the pilot reviewed for this proposal, Qwen3 4B did not complete search or Inbox tasks in the tested configuration. Other small models and settings would require their own evaluation.

## 9. Storage and open-source distribution

The primary data consists of Markdown files with a small set of metadata fields and ordinary attachments. The SQLite FTS5 index can be rebuilt from the files. The owner can read notes in an ordinary text editor and give them natural-language titles. IDs and schema versions serve the software.

The proposed public source repository would separate these responsibilities.

| Proposed source directory | Purpose |
|---|---|
| `core/` | Parsing, links, search index, context retrieval, writes, configuration and common checks. |
| `modules/` | Projects and plans, Gantt, reporting, OKRs and additional domain features. |
| `templates/` | Starter vault, localization, basic formats and pages. |
| `.agents/skills/` | Portable instructions for user operations. The client discovers and loads the selected skill. |
| `interfaces/` | The CLI for commands from Codex, Obsidian integration, and the local browser dashboard in workspace and demo modes. |
| `examples/` | Synthetic areas and related projects, kept separately from the clean starter template. |
| `tests/`, `docs/` | Contracts, scenarios, installation, setup, updates and contribution information. |

This proposed layout applies to product source code. The owner’s vault keeps the sections described in section 3. A distribution may include a small integration adapter. Editable vault data stays separate from product source files.

The proposal calls for building a public distribution from explicitly selected files with a fresh version history. The owner’s working vault remains private. Check rights to the code and third-party components before selecting a license. Examples, test data, settings and archives must exclude real work records, corporate connections and personal observations.

The first release should identify the operating systems and AI clients actually tested. The targets are macOS and Windows. Each needs a successful installation on that platform. Developers may use Git for version history. Owners need an accessible way to undo a change or restore a backup without learning Git.

Product updates must preserve notes, custom formats, manually set due dates and sources. A schema change requires a separate, verifiable migration with a preview and a recovery path. Installation into an existing folder starts with diagnostics before any file is replaced.

## 10. Delivery plan by completed scenario

The demo, the working dashboard and stage 2 shipped, including Inbox, people and wording history. Three demo areas introduce the model. A separate generator tests the workspace with a print shop, home and garden, field notes, an empty area and a note without an area. Names and relationships are read from the files. [Roadmap and acceptance criteria (Russian)](../ROADMAP.md)

Stage 3 began with tasks and plans in Codex. The plan table and editable Gantt work in the dashboard and desktop Obsidian. Milestones and dependencies are available in the plan and through the skill. Closing a cycle saves its membership and known dates in the plan’s Markdown. The same work items keep their IDs in the next cycle. Stage 4 added weekly reviews of closed plans and optional OKRs. A key result card stores its objective, measurements and links to existing tasks. Before an open alpha, installation, updates and recovery still need testing on the target platforms. [OKR walkthrough](guide.en.md#objectives-and-key-results)

The owner would like to add area templates and illustrations to the dashboard later. A ready-made example would help people start their own topic using the shared card model. The selection of topics, images and library design remain open.

### Required end-to-end checks

- Create three areas in one clean vault. From a new chat, find the decisions for each of two IT projects, the answer in a personal reference note and an observation about a perfume sample. Open each answer’s source lines.
- Add a fourth area on any topic in the demo, save original material and answer a new question using the same operations.
- Change a decision for one project in Obsidian. With the dashboard closed, ask in a new Codex chat about decisions for both projects. Open each citation and compare it with the current file.
- Save text, a document and a screenshot in Inbox. Check their contents in Obsidian and verify they appear in the Codex review queue.
- Use the vault for personal and work activities at the same time. Enabling a format in one area must leave the other areas’ choices independent.
- Rename an area and move a file. Verify that links still work and that linking a note to several areas keeps a single copy.
- Open the same project in an ordinary plan, in Gantt and in an OKR. Check that the due date and status agree across views.
- Make a manual edit while the assistant is working. Verify that the system detects it and that a retry after an interruption preserves the edit and applies each action once.
- Leave a project undated and a person’s availability unspecified. These unknowns must remain visible without invented estimates.
- Save an ordinary note without corporate fields or reports. A vault with no employees or OKRs must still work.
- Update and roll back. Verify that custom formats, attachments and confirmed decisions survive both operations.
- Check that search results and required rules fit the agreed reading budget. Identify any missing context explicitly.

## 11. Existing components and remaining work

| Status in this proposal | Components |
|---|---|
| Implemented in the Second Brain prototype | Folder initialization, areas, projects and notes with stable IDs, version-checked writes, answers with citations in Codex, card editing, relationship map, status overview, a separate demo with its own question interface, Inbox capture and review, and people cards with original quotations and wording history. |
| Experience from the owner’s working project | Rule and glossary retrieval, diagnostics, reading budgets, recovery of interrupted correction processing and Gantt operations. |
| Early vault pilot | Standalone reading with the `personal` profile outside the owner’s working vault. |
| Implemented in stage 3.1 | Tasks, plans linked by ID, previews of due date changes and history stored in the task card. |
| Implemented in stages 3.2–3.5 | Editable Gantt, independent dates, milestones and dependencies, cycle closure and access to the cycle summary. |
| Implemented in stages 4.1–4.2 | A weekly review of a closed plan with sources, and optional key results with measurement history and links by task ID. |
| Implemented for people | A single person card can belong to several groups. The owner can choose their own card and team independently. Codex can use membership and its sources for questions and decisions. |
| Planned for Second Brain | Custom formats, area templates and illustrations, installation and updates. |
| Outside the initial scope | Multi-user editing, a hosted module marketplace, a proprietary cloud sync service, a standalone operating system or application replacing Obsidian, and a mandatory vector database. |

The early pilot’s `vault_profile.py` module supported two profiles. The owner’s working vault used one. The other, `personal`, included the `find` route and demo folders. The Second Brain prototype already supports creating areas with commands. Additional area features are intended to use settings that can be validated.

## 12. Questions for further agreement

The three examples can test whether people understand the folder names, can distinguish the source of each project’s decision and can add their own area. The proposal leaves the contents of the first Gantt release for the design of stage 3. Branding and a catalog of integrations can be discussed once the core model has been tested.
