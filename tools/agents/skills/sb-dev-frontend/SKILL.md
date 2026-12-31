---
name: sb-dev-frontend
description: >-
  Use when developing or refactoring Web UI JS modules, CSS stylesheets, HTML pages,
  or RU/EN localization in `second_brain/web/` and `second_brain/interfaces/web/{html_en,web_language}.py`.
  Maps shared UI primitives, fan-out and CSS ratchets, `data-i18n*` rules, and frontend test commands.
---

# Second Brain Frontend & Localization Development Map

Repo-internal skill (excluded from wheel and `dist/second-brain.zip`). Reuse shared UI primitives and CSS tokens instead of hand-rolling dialogs, pagers, banners, or raw styles.

## Reusable Frontend Primitives (Check First)

| Concern | Canonical Module / Symbol |
|---|---|
| Modal form submit (`busy`/`inert`, focus restore, `409` conflict action) | `second_brain/web/shared/editor-dialog.js` (`openFormActionDialog`) |
| HTTP transport, owner session check, context/glossary/ops API calls | `shared/api.js` (`api`, `isOwnerSession`, `fetchOps`, `fetchContextCatalog`, `postContextAction`) |
| Pagination controls & localized `" из "` range | `shared/pager.js` (`renderPager`, `formatRange`) |
| Medium date/time formatting & `formatStamp` | `shared/date-format.js` (`formatMediumDateTime`) |
| Prompt preview + clipboard copy modal | `shared/clipboard.js` (`openPromptCopyDialog`, `copyControls`) |
| Record / Obsidian links (`cardLinks`), record type/field names | `shared/obsidian.js`, `shared/record-document.js` |
| UI localization, search normalization, `/guide` links, EN message barrel | `shared/i18n.js` (`uiText`, `catalogSearchText`, `guideURL`), `shared/messages/index.en.js` |
| Personalization `preview -> token -> apply` & 3-way conflict merge | `personalization/preview-transaction.js`, `personalization/context-conflict.js` |
| Overview ops/drafts banners, paged diff (`16 KiB`), labels | `overview/ops-shared.js` (`opCommandLabel`, `draftKindLabel`, `renderOpsBanner`, `renderPagedDiff`) |
| Gantt/Offplan shared cells, `planQuarter`, `kindPrefix`, `withDraftParam`, `krKindFilter` | `gantt/gantt-rows.js`, `gantt/gantt-axis.js`, `gantt/draft-mode.js`, `gantt/gantt-layers.js` |

## Strict Frontend & Localization Invariants

- **Size & fan-out ceilings (`tests/frontend-architecture.test.mjs`):**
  - JS `<= 500` lines (hard ceiling `<= 650`), functions `<= 150` lines, CSS `<= 450` lines.
  - Fan-out `<= 12` for entrypoints (`workspace.js`, `app/workspace.js`, `gantt/gantt.js`, `gantt/gantt-view.js`) and `<= 8` for domain/shared modules. When a caller is at `8/8` or `12/12`, place shared helpers in an already-imported `shared/*` module or replace an import 1-for-1.
  - Never import domain/`app/` from `shared/`; never import `workspace.js` from domain modules; `0` SCCs, `0` `window.*`/`globalThis.*`, `0` `innerHTML`, `0` `fetch()` outside `shared/api.js`.
- **Locked CSS (`20` `CANONICAL_CSS_FILES`):** Never add a 21st `.css` file or any JS/CSS under `second_brain/web/en/`. Consolidate shared utility classes (`.sr-only`, banners, pills, action links, tabs, search wrappers) into `base.css` and shared variables (`--masthead-height`, surface mixes, theme colors `#fdfdfc` / `#141916`) into `tokens.css`. Keep `0` raw hex colors outside `tokens.css`.
- **Static HTML & RU/EN parity:**
  - `workspace.html` and `about.html` use explicit `data-i18n*` attributes translated server-side by `HTMLParser` in `second_brain/interfaces/web/html_en.py` (never raw paragraph `.replace()` tuples).
  - Add new EN message chunks through `second_brain/web/shared/messages/index.en.js` (keeping `shared/i18n.js` fan-out at `1` and every message file `<= 500` lines). Do not duplicate keys between `web-messages.en.json` and `shared/messages/*.en.js`.
  - Keep `web_language._REASON_CODE_EN` synchronized with `core.api.REASON_CODES`.

## Verification Gate

```sh
PATH="/opt/homebrew/bin:$PATH" node --test tests/frontend-architecture.test.mjs tests/workspace-language.test.mjs
PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs
PATH="/opt/homebrew/bin:$PATH" python3 -m unittest tests/test_html_en_i18n.py tests/test_starter_packs_browser.py -v
```
