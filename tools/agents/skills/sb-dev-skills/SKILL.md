---
name: sb-dev-skills
description: >-
  Use when creating, editing, or reviewing Second Brain skills: user-shipped vault skills
  (`.agents/skills/brain-*`), Layer B opt-in Starter Packs (`second_brain/personalization/context_packs.py`),
  or repo-internal dev skills (`tools/agents/skills/`). Enforces size budgets, bilingual metadata,
  manifest/starter registration, anchor hygiene, and packaging checks.
---

# Second Brain Skill Authoring & Optimization Map

Repo-internal skill (excluded from wheel and `dist/second-brain.zip`). Follow the exact layer contract below instead of guessing limits or registration points.

## 1. Choose the Right Layer First

- **User vault skills (`.agents/skills/brain-*`, Layer A):** Shipped to every user vault via `dist/second-brain.zip` and `pyproject.toml`. Keep them universal and domain-agnostic (never put `second-brain` repo dev rules or owner-specific facts here). Extend an existing `brain-*` skill when the operation fits.
- **Opt-in Starter Pack skills (`second_brain/personalization/context_packs.py`, Layer B):** Reusable situational methodologies installed only by explicit owner action (`0` auto-install on `init` / `install-skills`).
- **Repo-internal dev skills (`tools/agents/skills/sb-dev-*/SKILL.md`):** Auto-discovered in this repo via `.agents/skills.json` and excluded from wheel/ZIP. Keep concise (`<= 80` lines) with zero duplication of `AGENTS.md` or general coding advice.

## 2. Layer A Rules (`.agents/skills/brain-*`)

- **Format & budgets:** Compact English `SKILL.md` (`<= 6,144` UTF-8 bytes; aim for ~25–35 lines). Offload examples, schemas, and detailed checklists into `references/*.md` (loaded on demand).
- **Required headers:** Bilingual YAML `description` (`EN summary. Краткое RU описание.`) and explicit `Respond in the owner's language.` directive in `SKILL.md`.
- **Literal contracts:** Never alter CLI flags, JSON keys, error codes, or parser-significant Russian card headings (`## На столе`, `## Коротко`, `## События`, `## Источники`, `## Личные наблюдения`, `## Связи и проверка`).
- **Standalone scripts (`scripts/*.py`):** Must run under `python3 -B -S` and `-I` with zero `second_brain` imports; any shared contract needs a parity test (see `sb-dev-gateway-packaging`).
- **Registration & upgrade safety (all 5 points must stay in sync):**
  1. Register new/moved skill files in `second_brain/vault/skills_manifest.py` (`SKILLS_INVENTORY`).
  2. Mirror exact entries in `pyproject.toml` `[tool.setuptools.data-files]`.
  3. If updating `_START_RU` or `_START_EN` in `second_brain/vault/vault_starter.py`, keep each `<= 4,608` UTF-8 bytes and **append previous hashes to `_LEGACY_STARTERS`** first so existing vaults upgrade cleanly.
  4. Update any changed `#anchor` links across `.agents/skills/`, `docs/`, and `gateway/README.md` (`0` broken links/anchors).
  5. Rebuild `dist/second-brain.zip` (`python3 tools/build_package.py`) and verify wheel isolation (`python3 tools/build_wheel.py --out-dir /tmp/sb-wheel-check --json`).

## 3. Layer B Rules (`second_brain/personalization/context_packs.py`)

- Follow `Authoring Optimal Situational Skills` in `.agents/skills/brain-personalize/references/context-skills.md`:
  - English technical prose without trailing `\n`, `1,000–1,500` UTF-8 bytes (`~250–380` tokens), strict 4-block structure (`Scope & role`, `FORBIDDEN`, `REQUIRED`, `VERIFICATION GATE`).
  - Inclusive `condition` (`<= 240` chars) and disjoint `operations` to avoid co-firing past `2–3` active skills (core cap `4`).
- Update `tests/test_starter_packs.py` (`_EXPECTED_SKILLS`) and `docs/multi-agent-context-skills-spec.md` synchronously when changing any Starter Pack skill body or metadata.

## 4. Verification Gate

```sh
python3 tools/build_package.py
python3 tools/build_wheel.py --out-dir /tmp/sb-wheel-check --json
PATH="/opt/homebrew/bin:$PATH" python3 -m unittest \
  tests/test_skills_migration.py \
  tests/test_package_build.py \
  tests/test_skills_upgrade.py \
  tests/test_packaging.py \
  tests/test_starter_packs.py \
  tests/test_context_skills_package.py -v
```
