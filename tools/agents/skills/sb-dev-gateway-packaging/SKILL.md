---
name: sb-dev-gateway-packaging
description: >-
  Use when developing or modifying `second_brain/gateway/`, `gateway/second_brain_gateway/`,
  `.agents/skills/*/scripts/`, `tools/`, `pyproject.toml`, or `examples/`. Enforces runtime
  isolation boundaries (`-B -S`/`-I`, ZIP vs wheel), parity contracts, and packaging checks.
---

# Second Brain Gateway, Skill Scripts & Packaging Map

Repo-internal skill (excluded from wheel and `dist/second-brain.zip`). Every change across these paths must respect four distinct runtime boundaries.

## Runtime & Packaging Boundaries

| Surface | Runtime Constraint | Sharing Strategy |
|---|---|---|
| `second-brain` wheel (`pyproject.toml`, `tools/build_wheel.py`) | Python `>= 3.9`, `dependencies = []` (`Requires-Dist: None`); excludes `tools/`, `tests/`, `examples/`, `private/`, `second_brain/web/en/` | Normal imports inside `second_brain/`; repo-only skills stay in `tools/agents/skills/` (never in `.agents/skills/`). |
| Offline ZIP (`tools/build_package.py` -> `dist/second-brain.zip`) | Bundles only `install.py`, `vault_starter.py`, `START-HERE.md`, `manifest.json`, `payload/.agents/skills/brain-*` | Share starter constants & `AGENTS.md`/`CLAUDE.md` linking via zero-import `second_brain/vault/vault_starter.py`; manifest building via `skills_manifest.py`. |
| Vault skill scripts (`.agents/skills/*/scripts/*.py`) | Must execute standalone under `python3 -B -S` and `python3 -B -I` without `second_brain` on `sys.path` | Keep pure-stdlib contracts synchronized with `second_brain/gateway/client_contract.py` and verify exact parity in `tests/test_packaging.py` / `tests/test_gateway_contract_parity.py`. |
| `second-brain-gateway` (`gateway/second_brain_gateway/`) | Python `>= 3.11`, depends on `second-brain>=0.2.0` | Import shared constants/helpers directly from `second_brain.gateway.api` and `second_brain.core.api`; share v1/v2 base models (`RuleBase`, `SpecBase`, `BindingBase`, `RouteBase`) and `defaults.py` categories. |

## Mandatory Parity Contracts (Never Let These Drift)

1. `second_brain/gateway/client_contract.py` ↔ `.agents/skills/brain-environment/scripts/client_adapters.py` (YAML frontmatter parser, `render_antigravity_hook`, Codex `sandbox_mode == "read-only"` & `approval_policy == "never"`, Claude `TOOL_RE`, `parse_canonical_serve_options`, `is_vault_root`).
2. `second_brain/gateway/clients.py` ↔ `.agents/skills/brain-environment/scripts/environment.py` ↔ `gateway/second_brain_gateway/client_plan.py` (exact `shared_workspace_subagent` warnings including `shared_parent_permissions`).
3. `second_brain/gateway/catalog.py:LOCAL_TOOLS` ↔ `second_brain/interfaces/mcp/mcp_schemas` / `tool_registry.py`.
4. `second_brain/core/storage.py` (`FOLDERS`, `START_PAGES`, `ENGLISH_START_PAGES`, `LANGUAGE_FILE`) ↔ `second_brain/vault/vault_starter.py` (used by `tools/install.py` and `skills_install.py`).
5. `second_brain/vault/skills_manifest.py` ↔ `pyproject.toml` `[tool.setuptools.data-files]` ↔ `.agents/skills/brain-update/scripts/compare.py:SKILLS_MANIFEST`.
6. Synthetic vault generators in `examples/*_vault.py` reuse `examples/_scaffold.py` and import `second_brain.core.api`.

## Verification Gate

```sh
python3 tools/build_package.py
python3 tools/build_wheel.py --out-dir /tmp/sb-wheel-check --json
PATH="/opt/homebrew/bin:$PATH" python3 -m unittest tests/test_packaging.py tests/test_package_build.py tests/test_gateway_contract_parity.py tests/test_skills_migration.py -v
PYTHONPATH="$PWD:$PWD/gateway" /Users/unknown_ru/.local/share/uv/tools/second-brain-gateway/bin/python -m unittest discover -s gateway/tests -v
```
