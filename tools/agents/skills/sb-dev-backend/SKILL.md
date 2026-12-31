---
name: sb-dev-backend
description: >-
  Use when developing or refactoring Python backend modules inside `second_brain/`
  (`core`, `personalization`, `vault`, `search`, `inbox`, `people`, `projects`,
  `planning`, `okr`, `work`, `reports`, `interfaces/{cli,mcp,web}`). Maps canonical
  single-source-of-truth modules, architectural ratchets, and backend verification gates.
---

# Second Brain Backend Development Map

Repo-internal skill (excluded from wheel and `dist/second-brain.zip`). Always check existing single-source-of-truth modules before adding helpers, regexes, enum tuples, or state/transaction plumbing.

## Single-Source-of-Truth Registry (Reuse First)

| Concern | Canonical Module / Facade |
|---|---|
| Layer-0 digests, strict JSON/UTC, `HEX64_RE`, `UUIDV4_LOWER_RE`, `CONTROL_CHARS_RE`, `validate_request_id` | `second_brain/core/primitives.py` (via `core.api`) |
| Layer-0 `json_utf8_bytes`, text helpers; `StructuredStepErrorMixin` | `core/text_utils.py`, `core/types.py` |
| `sync_parent`, `ConflictError`, atomic file ops; SQLite timeouts/pagination/GC | `core/fs_ops.py`, `core/op_log_db.py`, `core/op_log.py:read_recovery_snapshot` |
| `PreparedTx` entry & file-guard builders (`build_tx_entry`, `build_camel_tx_entry`, `build_file_guards`) | `core/plan_transaction.py` (via `core.api`) |
| State buckets (`BUCKETS`, `state_bucket_rel_dir`, `UNSET`, `HISTORY_*_REL_DIR`) | `core/state_store.py` (via `core.api`) |
| Quarter/month/ISO date helpers & `RUSSIAN_MONTHS` | `core/entry_dates.py`, `core/calendar_phrases.py` (via `core.api`) |
| Markdown link/inline-code/thematic-break/origin/ID-marker helpers | `core/entry_matcher.py`, `core/source_lines.py`, `core/evidence.py`, `core/archive_reader.py`, `core/link_sections.py` |
| Record-kind `optional_scalars`, folder scopes, `ARCHIVE_SCOPES` | `vault/record_registry.py` |
| Journaled ops (`utf8_chunk`, exact-case checks, diff redaction, replay/commit) & visibility | `vault/ops_common.py`, `vault/ops_visibility.py`, `vault/lifecycle/rename_move.py` |
| Personalization shared JSON/FS/control-seal/retention/target/path helpers | `personalization/{primitives,repo_fs}.py` (via `personalization.api`) |
| Work/KR folders, `KR_KIND_BAND_ORDER`, `effective_kr_kind`, `sort_plan_board`, OKR contracts & card builder | `work/{plan_core,plan_tree_core}.py` (`work.api`), `okr/{contracts,okr_create}.py` (`okr.api`) |
| Inbox markers, field labels, stream-action constants, chunk catalog | `inbox/{inbox_markers,inbox_chunks}.py` (`inbox.api`) |
| Shared CLI/MCP record access, compact projections, `stdin` JSON, Web params & `PendingTokenStore` | `interfaces/{record_access,projections}.py`, `interfaces/cli/stdin_json.py`, `interfaces/web/{http_params,personalization_web}.py` |

## High-Risk Pitfalls

- **Closed domain package set:** Add new modules inside the 14 existing domain packages (`test_domain_checks_cover_all_python_subpackages`); never create a new top-level `second_brain/<pkg>/`.
- **Layer-0 & storage locks:** `core/{fs_ops,primitives,text_utils,markdown_sections,types}.py` must have `0` internal imports; `core/storage.py` only `{fs_ops,types}`; `core/{plan_transaction,state_store}.py` only `{storage,types}`.
- **Eager `interfaces/mcp/__init__.py` cycle trap:** Never import `interfaces.mcp.*` from shared `interfaces/*.py` modules (`record_access.py`, `projections.py`) — `interfaces/mcp/__init__.py` eagerly imports `mcp_server.py`. Put shared constants in `interfaces/record_access.py` or `interfaces/projections.py` and import them *into* `interfaces/mcp/`.
- **Ceilings & ratchets:** `<= 650` lines/file, `<= 150` lines/fn, `0` cross-module `_`-private access, `0` SCCs, `0` exact cross-file AST clones (`>= 12` lines), `from __future__ import annotations` for Python `>= 3.9`.
- **MCP schemas:** Reuse `<domain>.api` enum tuples and shared `*_read_properties()` / `*_READ_ACTIONS` in `interfaces/mcp/mcp_schemas/`; keep `interfaces/mcp/tool_registry.py` and `second_brain/gateway/catalog.py:LOCAL_TOOLS` in sync.

## Verification Gate

```sh
PATH="/opt/homebrew/bin:$PATH" python3 -m unittest tests/test_architecture.py tests/test_domain_boundaries.py tests/test_types.py -v
/usr/bin/python3 -m unittest tests/test_architecture.py tests/test_domain_boundaries.py tests/test_types.py -v
.venv/bin/mypy --python-version 3.9 --follow-imports=silent <modified_modules>
PYTHONPATH="$PWD:$PWD/gateway" /Users/unknown_ru/.local/share/uv/tools/second-brain-gateway/bin/python -m unittest discover -s gateway/tests -v
PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v
```
