# Contributing to Second Brain

Thank you for your interest in contributing to Second Brain!

## Core principles

- **Local-first & zero runtime dependencies:** The Python package (`second_brain/`) uses only the Python standard library (including `sqlite3` with FTS5) and zero external runtime packages. Do not add third-party Python or Node.js runtime dependencies without prior agreement.
- **Markdown is the source of truth:** Human-readable notes, cards, plans, and reports stay ordinary Markdown files editable in Obsidian or any text editor. Machine-managed audit/state metadata belongs in `Settings/State/*.json`; rebuildable search indexes live in `.second-brain/`.
- **Exact attribution:** Never invent dates, progress percentages, authorship, or citations. Every AI-generated summary, event, or readiness estimate must cite an exact verified file path and line number.
- **Universal design across directions:** Verify new vault workflows across three coexisting synthetic directions (IT projects, personal life, and perfumery — see `examples/`). Do not hardcode a single persona or company workflow into the core engine.
- **Clean architecture:** Maintain zero circular imports (`0 SCC`) and layer-0 boundaries enforced by `tests/test_architecture.py`.
- **Bilingual Web UI:** Every user-facing `uiText("...")` string in `second_brain/web/*.js` must have a matching English entry in `second_brain/web/workspace-messages-en.js` (verified automatically by `tests/workspace-language.test.mjs`).

## Development setup

Clone the repository and install in editable mode (Python 3.9+ and Node.js 20+ recommended):

```sh
git clone https://github.com/slava8519/silver-system.git
cd silver-system
uv tool install --editable .   # or: pip install -e .
```

## Running tests

Run both test suites before opening a pull request:

```sh
# Python backend, MCP, CLI, packaging, architecture, and Chromium E2E tests
python3 -m unittest discover -s tests -v

# Node.js Web UI, Gantt, Markdown editor, and bilingual copy tests
node --test tests/*.mjs
```

> Chromium browser E2E tests automatically skip when Chromium is not installed locally.

## Pull request checklist

- [ ] Added or updated unit/integration tests covering the change.
- [ ] `python3 -m unittest discover -s tests -q` passes with `0` failures and `0 SCC`.
- [ ] `node --test tests/*.mjs` passes with `0` failures (including `workspace-language.test.mjs`).
- [ ] All relative links in updated Markdown docs and `.agents/skills/` resolve cleanly.
- [ ] No personal vault paths, real names, or private data appear in code, tests, or docs.
