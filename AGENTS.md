---
type: doc
schema_version: 1
updated: 2026-12-07
---

# Instructions for the Second Brain project

This is an independent product-design project. Treat the directory containing this file as the project root and resolve project paths relative to it.

## Start here

For everyday vault tasks, choose the matching project skill in `.agents/skills/` from its name and description. Load its instructions and use its targeted CLI commands with the selected vault. Resolve a supplied relative vault path from the working directory and pass it directly to the CLI; check that one directory if needed. If the vault is ambiguous, ask which one to use. Expand to another skill or source when the task calls for it.

For product development, read `README.md`, `ROADMAP.md`, and the relevant documents in `docs/`. In the owner's workspace, also read the local `NEXT-SESSION.md` and consult the internal mapping in `private/` when discussing compatibility with the original working system. Do not treat the neighbouring product draft as an approved specification.

## Product decisions

- One universal second brain; personalisation primarily through directions. Do not require users to choose a personal-versus-manager identity.
- Check the same operations on three coexisting synthetic directions: managing several IT projects, personal life, and perfumery (generated via `examples/`).
- AI clients with the universal skills and local CLI (`second-brain --vault ... --json`), Obsidian, and the local web dashboard are the owner's everyday tools. Use CLI commands for managed records and follow citations to the source line. A complete answer or verified write receipt can finish a simple request. For explicitly identified unrestricted plain text outside managed areas, follow brain-ask. Use brain-record for a standalone draft in Drafts/. Gateway is reserved for external MCP servers in a separate restricted session. Keep local operations independent of MCP tool schemas and Gateway releases. The local web dashboard manages directions, projects, tasks, plans, Gantt, OKRs, and reports, shows the vault's structure, links, attention summary, and current state, and collects text, files, and screenshots in Inbox for later processing. Keep owner clarification questions in the Inbox review. Use the same Markdown records and shared operations across interfaces.
- Cover each new user-facing vault operation with a focused, portable skill, extending an existing one when it fits. Keep domain-specific facts in the vault. Check the result, its sources or write revision, and the amount of data returned to the agent on synthetic examples. Browser controls invoke the shared operations directly.
- All directory names must be English. Documentation, note contents, titles, and direction names may use the owner's preferred language.
- People are first-class cross-cutting entities with one canonical card per person. Team membership, roles, observations, and reviews are separate concepts.
- **Privacy barrier for `People/`:** never read `People/*.md` or `Settings/Owner.md` directly via filesystem or shell tools (`read_file`, `cat`, `grep`, `rg`). Always access people and owner context through the CLI (`second-brain --vault ... person` / `owner-context`, with `python3 -m second_brain` fallback if `second-brain` is not on `PATH`). Keep personal observations private (`personal=false` by default) unless the owner explicitly asks for personal context.
- When a decision depends on who the owner means by “I” or “my team”, read the selected vault’s owner context through `brain-person`. Use its explicit membership links to identify people, and consult sourced records for their responsibilities and availability.
- A direction is persistent; a project has a finite outcome; a cycle or plan groups existing work. Preserve this distinction for the current high season.
- Projects and OKRs are optional ways to organize a direction's work. A task may belong directly to a direction or to a project. People choose their project and reporting formats. A plan groups work by stable ID. Gantt is an optional view and editing interface over the existing work records. A task card stores its agreed due date (`due`), optional forecast (`forecast`) and confirmed completion (`completed`) independently. Date changes and their history belong to the task.
- The local web dashboard (`work --port 0`) is the shared editor for plans, Gantt, OKRs, cards, and reports, with `obsidian://` links to open any Markdown file in Obsidian Desktop. Store summaries, sourced events, and owner corrections in the card for the selected task, plan, objective, or key result, and keep structured/audit machine state in `Settings/State/*.json`. A grouping specific to one plan gets its own Markdown card on its first edit. Keep the two-way flow discoverable through the planning skill.
- Preserve source attribution, history, stable identity, and manual decisions. Never invent dates, progress, authorship, or coverage to complete a template.
- Keep the initial implementation small: Markdown, ordinary attachments, a rebuildable index, and tested commands. Do not introduce a separate application, workflow platform, or vector database without an agreed need.

## Architecture and code quality rules

- **No cross-module `_`-private access:** Never import or access `_`-prefixed symbols from another `second_brain` module (`from .mod import _x`, `from ..pkg.mod import _x`, `from second_brain.mod import _x`, `mod._x`, or `getattr(mod, "_x")`, excluding `__dunder__` names). Promote shared helpers to public APIs and route cross-domain calls through domain facades. Enforced as a ratchet by `tests/test_architecture.py` against `tests/architecture_baseline.json` (currently `0` cross-module private accesses).
- **Strict layering and zero circular imports:** Maintain `0` strongly connected components (`0` SCCs) across `second_brain/`. Non-interface modules must never import interface modules (`__main__`, `webserver`, `work_control`, `web_language`, `mcp_*`, `*_cli`, `*_web`, or `interfaces.*`). Layer-0 primitives (`core/fs_ops.py`, `core/text_utils.py`, `core/markdown_sections.py`, `core/types.py`) must have zero internal `second_brain` imports; `core/storage.py` may depend only on `core.{fs_ops,types}`, and `core/plan_transaction.py` / `core/state_store.py` only on `core.{storage,types}`.
- **Domain subpackages, facades, and interface fan-out:** Keep `<= 5` root `.py` files directly in `second_brain/` (entrypoints only). Interface modules (`interfaces/{cli,mcp,web}`, `__main__`, `mcp_server`) must import domain packages (`core`, `search`, `vault`, `inbox`, `people`, `projects`, `planning`, `okr`, `reports`) only through `<domain>.api` facades (plus `core.{archive_reader,citations,evidence}`), and interface entrypoints (`__main__`, `interfaces.cli.runner`, `interfaces.cli.subcommands`, `mcp_server`, `interfaces.mcp.mcp_server`, `interfaces.web.webserver`) must stay within `<= 12` direct and `<= 12` domain-facade imports.
- **Module and function size ceilings:** Keep new and refactored modules `<= 650` lines per file and functions/methods `<= 150` lines (outside static data tables). Existing monoliths are capped at their recorded sizes in `tests/architecture_baseline.json` and may only shrink.
- **Type annotations and Python `>=3.9` compatibility:** Annotate parameters and return types on new and modified public functions (maintaining `>= 80%` coverage across public `second_brain/core/` modules using `second_brain/core/types.py`). Include `from __future__ import annotations` whenever using PEP 585/604 syntax (`list[str]`, `X | Y`) so compatibility with `requires-python = ">=3.9"` in `pyproject.toml` holds.
- **Zero runtime dependencies:** Keep `dependencies = []` in `pyproject.toml`. Static type checkers (`mypy` or `pyright`) and linters are dev-only tools and must never add `Requires-Dist` entries to built wheel metadata (`tests/test_packaging.py` enforces `Requires-Dist` is `None`).
- **Frontend module & function size ceilings:** Keep logical JS modules in `second_brain/web/` `<= 500` lines (within the `<= 650` hard ceiling, excluding static i18n message dictionaries), JS functions/methods `<= 150` lines, and CSS files `<= 450` lines. Existing monoliths are ratcheted in `tests/frontend_architecture_baseline.json` and may only shrink.
- **Frontend dependency graph, layering & fan-out:** Maintain `0` circular ES imports (`0` SCCs) across `second_brain/web/**/*.js`. Keep `shared/` utilities and leaf primitives (`workspace-language.js`, `toast.js`, `theme.js`, `markdown-format.js`, `note-links.js`) at `0` imports from domain or `app/` modules; domain modules must never import `workspace.js` or `app/workspace.js`. Keep fan-out `<= 12` for entrypoints (`workspace.js`, `gantt`) and `<= 8` for domain modules (ratcheted in `tests/frontend_architecture_baseline.json`).
- **Frontend globals, DOM safety, transport & `/en/` routing:** Maintain `0` writes to `window.*` or `globalThis.*`, `0` new `innerHTML` uses (legacy help files ratcheted down to `0`), and `0` direct `fetch()` calls outside `shared/api.js` (ratcheted from `workspace.js`). Never create JS or CSS modules inside `second_brain/web/en/` (`/en/` is reserved for English HTML routing in `interfaces/web/intake_web.py`).
- **Frontend & browser test runner `PATH`:** Always run `PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs` and `PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v` so `tests/frontend-architecture.test.mjs`, `tests/workspace-language.test.mjs`, and all Chromium CDP E2E tests execute with `0` skipped tests.

## Scope and safety of changes

Work within this project. Do not migrate, rename, edit, or clean up the owner's neighbouring working vault as a side effect. A future migration needs a separate plan preserving fields, sources, links, and history.

This project contains design documents, a zero-dependency Python package (`second-brain` CLI, legacy `second-brain-mcp` compatibility entrypoint, and local web dashboard), and portable agent skills (`.agents/skills/`). Run its own checks with `python3 -m unittest discover -s tests -v` and `node --test tests/*.mjs`, and record observed results. Do not run parent-vault maintenance commands against this project. Public distribution and a Git repository are separate decisions.

For document edits, verify internal links and consistent terminology. When adding code, introduce relevant tests and document actual checks in the handoff.

The `private/` directory contains internal mappings for the owner's working system and must not enter a public distribution. Use synthetic examples for a future public starter. Publication, a licence choice, and copying working code are separate decisions; do not publish automatically.

In the owner's workspace, keep `NEXT-SESSION.md` current when a decision changes. Distinguish agreed requirements, design proposals, implemented features, and verified outcomes.
