# Contributing to Second Brain

Thank you for your interest in contributing to Second Brain!

## Core principles

- **Local-first & zero runtime dependencies:** The Python package (`second_brain/`) uses only the Python standard library (including `sqlite3` with FTS5) and zero external runtime packages. Do not add third-party Python or Node.js runtime dependencies without prior agreement.
- **Markdown is the source of truth:** Human-readable notes, cards, plans, and reports stay ordinary Markdown files editable in Obsidian or any text editor. Machine-managed audit/state metadata belongs in `Settings/State/*.json`; rebuildable search indexes live in `.second-brain/`.
- **Exact attribution:** Never invent dates, progress percentages, authorship, or citations. Every AI-generated summary, event, or readiness estimate must cite an exact verified file path and line number.
- **Universal design across directions:** Verify new vault workflows across three coexisting synthetic directions (IT projects, personal life, and perfumery — see `examples/`). Do not hardcode a single persona or company workflow into the core engine.
- **Clean architecture** — Follow [the project rules](AGENTS.md#architecture-and-code-quality-rules). The [Python](tests/test_architecture.py) and [frontend](tests/frontend-architecture.test.mjs) suites check import graphs, layer boundaries, module sizes and function lengths.
- **Bilingual Web UI** — Add English translations of fixed `uiText("...")` strings to [the message dictionaries](second_brain/web/shared/messages/). [Language tests](tests/workspace-language.test.mjs) check coverage and duplicate keys. Preserve the language of user content.

## Code quality checks

| Area | Requirements for new code |
|---|---|
| Both | No circular imports. Keep functions at 150 lines or fewer. Existing size exceptions may only shrink. |
| Python | Up to 650 lines per module. Annotate public functions. Use domain facades and public helpers. Keep interfaces out of domain packages. |
| Web | Up to 500 lines per logical JS module and 450 per CSS file. Use `shared/api.js` for HTTP and DOM methods for rendering. Avoid writes to browser globals and `innerHTML`. |
| Saved data | Test edits against current revisions, retries, conflicts and source links. Keep manual decisions and custom Markdown intact. |

## Development setup

Clone the repository and install in editable mode. Use Python 3.9 or later and Node.js 22 or later with built-in WebSocket support for browser tests.

```sh
git clone https://github.com/slava8519/silver-system.git
cd silver-system
uv tool install --editable .   # or: pip install -e .
```

## Running tests

When changing a bundled skill, its references or scripts, the ZIP instructions or the installer, run `python3 tools/build_package.py` and include the updated [skills archive](dist/second-brain.zip) in the same change. The [packaging tests](tests/test_package_build.py) compare its contents with a fresh build. Keep the archive and the Python package aligned when adding a skill.

Run both test suites before opening a pull request. The PATH prefix also works on Apple Silicon Macs with Homebrew.

```sh
# Python backend, MCP, CLI, packaging, architecture, and Chromium E2E tests
PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v

# Node.js Web UI, Gantt, Markdown editor, and bilingual copy tests
PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs

# JavaScript type check with the same TypeScript version as CI
npm exec --package=typescript@6.0.3 -- tsc --noEmit

# Static checks with the development version of mypy specified in CI
python3 -m mypy --strict second_brain
python3 -m mypy --explicit-package-bases --python-version 3.11 tools .agents/skills
ruff check --select E9,F63,F7,F82 --target-version py39 second_brain tools .agents/skills

# Offline checks for the analyst lab
python3 -m unittest discover -s lab/analyst/tests -v
```

Install Chrome or Chromium and check the skip count. [CI](.github/workflows/ci.yml) requires zero skipped tests on macOS and allows only the macOS-specific Vision/PDFKit integration to skip on Linux.

All Chromium tests use the shared launcher in `tests/browser_runner.py`. It creates a disposable profile for each test, selects the mock keychain on macOS and the basic password store on Linux, and disables sync. These settings apply only to the test process. For local checks without starting a browser, prefix the Python test command with `SECOND_BRAIN_SKIP_BROWSER_TESTS=1`. The launcher tests still run with mocked subprocesses. This partial run skips the browser scenarios and does not replace the full CI check.

For Gateway changes, install both packages from the same checkout in an isolated Python 3.11+ environment. Run `python3 -I -m unittest discover -s gateway/tests -v` there. CI also checks the Gateway types, public dependencies and package compatibility. The Windows job tests the core wheel and entry points.

## Pull request checklist

- [ ] Added or updated unit/integration tests covering the change.
- [ ] `python3 -m unittest discover -s tests -q` passes with `0` failures and `0 SCC`.
- [ ] `node --test tests/*.mjs` passes with `0` failures (including `workspace-language.test.mjs`).
- [ ] All relative links in updated Markdown docs and `.agents/skills/` resolve cleanly.
- [ ] No personal vault paths, real names, or private data appear in code, tests, or docs.
