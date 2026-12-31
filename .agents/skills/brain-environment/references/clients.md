# Gateway Client Setup for External MCPs

Select scope from the request: confirm the exact client and **separate client project** root for external sources first. If the target config falls inside the vault, a synced folder, or shared Git, warn explicitly and use an agreed separate project for private settings. Never auto-commit config files or enable project trust, plugins, or org permissions on your own.

| Client | `--project DIR` | `--user` | Notes |
|---|---|---|---|
| `codex` | `.codex/config.toml` (+ `.codex/agents/<name>.toml` for `subagent`) | `$CODEX_HOME/config.toml` or `~/.codex/config.toml` | TOML `mcp_servers`; script requires Python 3.11+. `role_subagent` inherits parent permissions (`shared_parent_permissions`) |
| `claude` | shared `.mcp.json` or subagent `.claude/agents/<name>.md` | top-level `mcpServers` in `~/.claude.json` | Claude Code. Subagent leaves `.mcp.json` untouched (`omitClaudeMd: true`, `tools`, `disallowedTools`); client manages user scope & `/mcp` |
| `antigravity` | `.agents/mcp_config.json` (+ `.agents/hooks.json`, `.agents/hooks/<name>.py`, `.agents/subagents/<name>.json` for `subagent`) | `~/.gemini/config/mcp_config.json` | Uses `~/.gemini/antigravity/mcp_config.json` only if it is the sole file; stops if both exist. `shared_workspace_subagent` relies on hooks (`hook_fallback_risk`) |

JSON handling needs Python 3.9+. If a server lives in a plugin, managed profile, or alternate scope, use the client's native tools in that scope rather than duplicating entries.

## Workflow

Run scripts from the skill directory or by full path (`$PROJECT` = agreed project/vault root, `$PRIVATE` = owner-only directory outside vault and Git; use `--user` instead of `--project "$PROJECT"` for user scope, noting `subagent` plans and non-empty `files`/`agentRoles` require `--project`). Never override client env vars to redirect configs.

```sh
python3 -IB scripts/environment.py --client codex --project "$PROJECT" list
```

`list` outputs only the target file, server names, transport family, enabled flag, entry `revision` hashes, and safe diagnostics: `isolation` (`separate_project`, `isolated_subagent`, `role_subagent`, `shared_workspace_subagent`, `none`, `mixed`), `bindings` (valid Gateway names/env IDs with `gateway`/`legacy`/`unchecked`/`absent` and `revisionState: "unknown"` offline), and `warnings` (`files_only`, `shared_parent_permissions`, `hook_fallback_risk`, `unprotected_main_window`). Paths, URLs, and secrets are omitted. **`files_only` warning:** file inspection never proves live client rights, plugins, or session isolation.

## Unified Connection

Local vault operations use `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`) with no MCP registration. For external sources in a separate restricted project, register `second-brain-gateway` (or `second-brain-gateway-<slug>` for distinct environments sharing one `--home` and active revision; duplicate env IDs in one scope yield `unchecked`). Gateway exposes only `Bundle.exposed(environment)` (`source__operation`) and never serves the vault; `second-brain-gateway` and `second-brain-gateway-*` are forbidden as source keys or `target` components.

After pinning and activating a policy, take the new [Gateway change plan](../../brain-gateway/references/rules.md#activation-and-rollback) for that environment. Verify the trusted executable path, canonical args (`serve --home ... --revision ... --environment ...`, using `--environment=-qa` for leading hyphens and optional `--session-units N`), policy hash, allowed environment ID, and env-var names, ensuring `--vault` is absent. Script format checks do not prove binary provenance. Keep private paths out of shared `.mcp.json` (use Claude Code's private scope + `/mcp` toggle).

### Connection Modes and Isolation

- **`separate_project` (default):** supported across all clients with strongest isolation via a vault-free directory; pass distinct `--name second-brain-gateway-<slug>` per environment.
- **Claude Code (`isolated_subagent`):** `second-brain-gateway client --mode subagent --client claude ...` produces `changes: []` + `.claude/agents/<agent-name>.md` (`omitClaudeMd: true`, closed `mcp__<server>__<tool>` `tools`, full `disallowedTools` including `Bash`, `Read`, `Write`, `Edit`, `Agent`, `Task`, and one inline stdio `mcpServers`), leaving `.mcp.json` untouched (a second Gateway entry in `.mcp.json` degrades `isolation` to `mixed` with `unprotected_main_window`). YAML is validated strictly in pure Python without tags, anchors, merges, duplicate keys, or widening fields (`permissionMode`, `hooks`, etc.).
- **Codex (`role_subagent`) & Antigravity (`shared_workspace_subagent`) — at owner discretion:** `second-brain-gateway client --mode subagent --client codex|antigravity ...` builds `--project` plans (including vault root; `--user` rejected) with candid diagnostics: Codex roles (`.codex/config.toml` + `.codex/agents/<name>.toml` via `agents.<name>.config_file`) inherit parent permissions (`shared_parent_permissions`), and Antigravity hooks (`.agents/hooks/<name>.py` + structural `PreToolUse` in `.agents/hooks.json` + `.agents/subagents/<name>.json`) carry `hook_fallback_risk`. Present these warnings on `plan` before `apply`.

```sh
python3 -IB scripts/environment.py --client codex --project "$PROJECT" plan "$PRIVATE/change.json"
python3 -IB scripts/environment.py --client codex --project "$PROJECT" apply "$PRIVATE/change.json" --plan "$PLAN"
```

`plan` performs zero writes (`changed` covers the entire artifact bundle; paths are verified under the trusted root with no `..`, symlinks, or `nlink > 1`, capped at `<= 256 KiB` per artifact, `<= 1 MiB` main config, `<= 64` files). On multi-file `apply`, restrictions, hooks, and roles are written first and MCP exposure last, each via temp file + `fsync` + `os.replace` with post-write byte verification and a recovery journal. Pass the fresh `plan` token after verifying approval, revision, names, `isolation`, warnings, env vars, and scope (skip `apply` when `changed=false`), and keep `receipt` for [rollback](#rollback). Prepare separate plans/receipts per scope and roll back in reverse order. Never blindly retry on failure — subsequent `plan`/`apply` reconciles incomplete journals (disabling access first) and stops with `recovery_conflict` on manual tampering.

`add` is idempotent for identical fields; updates use `second-brain-gateway client --replace` with verified revision (preserving disabled state and existing allowed tools unless updated). In shared `.agents/hooks.json`, only the target binding's rule is updated/removed while preserving third-party hooks and sibling Gateway bindings. Use the client's native editor if non-standard settings risk loss.

Verify in a fresh session that only approved external tools appear, with no direct duplicate source, intact `AGENTS.md`/`CLAUDE.md` rules, and verified Codex project trust or Antigravity app/CLI scope. Stop affected operations on denial without falling back to direct access.

## Modify Individual Connections

For disabling or removing an entry, build a private change file and run `plan` -> `apply`:

```json
{"changes":[{"op":"disable","name":"second-brain-gateway"}]}
```

One action per server name; `disable`, `enable`, and `remove` take only action and name (removing one binding leaves sibling bindings and shared `.agents/hooks.json` intact while another Gateway binding remains). In Claude Code use `/mcp` to toggle per-project access; `remove` deletes config only without revoking provider access. To pause one source behind Gateway, use [source pause](../../brain-gateway/SKILL.md#pause-or-denial).

`env_vars` accepts env-var **names** only (supported for Codex `env_vars`, Claude Code project `"env": {"VAR": "${VAR}"}`, and Antigravity project `"env": {"VAR": "${VAR}"}` exclusively with `--project` and `shared_workspace_subagent`; Antigravity user/non-subagent plans use `use_client_authentication_for_this_scope`). Never embed secret values in change files, URLs, or args. `readOnlyHint` and name filters never replace server-side permissions.

The script stores a private recovery journal and **full pre-change file backups** under `~/.local/state/second-brain/environment/` (`0700` dir, `0600` files on POSIX); never publish, print, or sync backups (use native client UI if local backups are disallowed). Avoid concurrent edits, then verify `list`, reload the client if needed, and run [profile verification](profile.md).

## Rollback

Pass the `receipt` from `apply`: the first command previews the undo plan, the second executes after confirmation (check impact on other tasks first).

```sh
python3 -IB scripts/environment.py --client codex --project "$PROJECT" rollback "$RECEIPT"
python3 -IB scripts/environment.py --client codex --project "$PROJECT" rollback "$RECEIPT" --plan "$UNDO_PLAN"
```

Rollback verifies expected file states, snapshots, and paths (supporting both multi-file recovery journals and legacy `.bak` receipts), restoring exact original bytes (including unrelated TOML/JSON sections) and deleting only newly created artifacts; manual post-apply edits stop rollback with a conflict requiring a manual fix. Profile, card, and provider rights are reverted separately.

Client references: [Codex](https://developers.openai.com/codex/mcp/), [Claude Code](https://code.claude.com/docs/en/mcp), [Antigravity](https://antigravity.google/docs/mcp/).
