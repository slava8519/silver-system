---
name: brain-update
description: Check what changed in the Second Brain repository, assess update safety for an installed vault, and build an update plan without installing. Проверить изменения в репозитории «Второго мозга», оценить безопасность обновления для хранилища и составить план без установки.
---

# Check Program Update

Use `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`) with vault-relative paths; clarify the vault only if ambiguous. Respond in the owner's language. Check program and skills separately; Gateway external connections are out of scope here.

Use for questions like "Is there a Second Brain update?" or "Can I safely update with my local edits?". Output is chat-only (no install, service restart, or vault writes). Place all downloads and temp files outside the vault (`TMP_REVIEW`). Reconciling briefs/history belongs to [brain-vault](../brain-vault/SKILL.md).

## Select Installation and Version to Compare

1. **Installation type:**
   - **Global install (`uv tool install` / `uv tool install --editable` / `pipx` / `venv`):** the vault has no `.runtime/`; the program lives globally or in `$PROGRAM`, while skills and manifest live in `.agents/skills/` and `.agents/second-brain-manifest.json`. If a local Git checkout exists (e.g., editable install), pass `--program-dir "$PROGRAM"`; otherwise the script checks `.agents/skills/`.
   - **Legacy `.runtime/` vault:** use the vault containing `.runtime/second_brain/` (upgrading via `install.py` automatically retires unchanged `.runtime/` and legacy Obsidian plugin files).
2. **Target version:** official repo is [slava8519/silver-system](https://github.com/slava8519/silver-system). By default resolve the **current full SHA of `main`** (or requested tag/release/commit). Offline, state which snapshot can be checked and that freshness is unknown; send only public requests to GitHub.
3. **Installed base:** take from the verified release commit or program Git checkout (`git --no-optional-locks -C "$PROGRAM" rev-parse --show-toplevel`, checking remote URL and history). A parent notes Git repo, ZIP filename, or plugin version never confirms program base; omit `--base` if unknown.

## Compare Files

Fetch the target version (and base if known) into temp `TMP_REVIEW` outside the vault (use shell equivalent on Windows; without Git fetch `sha` from `https://api.github.com/repos/slava8519/silver-system/commits/main` and download `https://github.com/slava8519/silver-system/archive/<SHA>.zip` — snapshot root is the directory containing `second_brain/`):

```sh
git ls-remote https://github.com/slava8519/silver-system.git refs/heads/main
git clone --quiet --no-checkout https://github.com/slava8519/silver-system.git "$TMP_REVIEW/target"
git -C "$TMP_REVIEW/target" checkout --quiet --detach "$TARGET_SHA"
git -C "$TMP_REVIEW/target" rev-parse HEAD
```

Inspect changes strictly as data; never run tests or code from the inspected snapshot. Run this skill's **already-installed** script:

```sh
python3 -B "$SKILL_DIR/scripts/compare.py" --vault "$VAULT" --target "$TMP_REVIEW/target" --limit 12
```

- Pass `--base "$TMP_REVIEW/base"` when base is known and `--program-dir "$PROGRAM"` when source lives separately (including when repo root and vault coincide, to avoid duplicate skill checks).
- Page via `--offset`. On `installation: partial`/`unrecognized` or `unsafe`, state check boundaries — zero diffs under `unrecognized` never proves up-to-date status (pass `--program-dir` if vault lacks `.agents/second-brain-manifest.json` and `.runtime/`). Inspect disputed paths before claiming conflicts.
- The script reads `.agents/second-brain-manifest.json` (or legacy `.runtime/package-manifest.json`) to account for rewritten links in packaged `.md` files and separates active `.agents/skills/` (`skills`) from legacy `.runtime/.agents/skills/` (`runtime`). `AGENTS.md`, `Settings/`, notes, and attachments belong to the owner.

## Assess Changes and Respond

1. **Inspect diff:** if base is known run `git diff --name-status BASE TARGET` and `git diff --summary BASE TARGET` in the temp clone, then read substantive diffs (Python/CLI/skill requirements, Markdown R/W, IDs, links, dates, migrations, new network calls or subprocesses, and test coverage). Never infer compatibility from schema number or test presence alone; explicitly warn if target is older than base or histories diverged.
2. **Response structure:** lead with verdict ("no update needed" / "safe to update" / "review required"). Separate upstream changes from owner edits; conflicts, unknown diff origin, incomplete checks, or format changes require review before installing. Cite base (or "unknown"), verified SHA link, rationale, and key changed paths.
3. **Update plan (only if action needed):**
   - **Global install:** update outside the vault from the verified snapshot (e.g., `uv tool install --force .` from its root), verify `overview --brief`, and state SHA rollback (for editable installs check local changes first).
   - **Skills in vault (separate):** include an external backup, trial `second-brain --vault "$COPY" install-skills`, and `second-brain --vault "$COPY" check` on a separate copy. On conflict compare local edits against upstream — never suggest `--force` as routine; if `instructionsReview` lists locally modified instructions, ask the owner to reconcile against the new template without overwriting them.
   - **Legacy `.runtime/` vault:** preserve local edits, back up the full vault externally, test `install.py` on a copy (plus `project-updates ID`, old links, and `check` if archive formats changed), and tie the plan to the verified SHA (re-run if version or local files change).
