# Gateway Rules

## Installation

Use a trusted product release. On POSIX with Python 3.11+ from a verified repo root run `uv tool install --python 3.13 --with "$PWD" ./gateway`; validate upgrades on an isolated setup first. Second Brain without Gateway continues working unchanged.

Verify `second-brain-gateway --help` and `second-brain-gateway status --vault "$VAULT"`. Set `VAULT` to an absolute vault path and `PRIVATE` to a `0700` directory outside Git, the vault, and synced folders, choosing unique names for new files. Set one absolute `SECOND_BRAIN_GATEWAY_HOME` for both admin commands and dashboard startup so load accounting and connection display match.

Dashboard install diagnostics distinguish `onPath` (available in `PATH`), `foundInUserBin` (executable regular file at `~/.local/bin/second-brain-gateway`, probed without executing — suggest full path or `PATH` setup instead of reinstalling), and absent. None of these proves live source rights or connectivity.

For investigations use a separate restricted project or a confirmed isolated subagent with zero access to local files, commands, raw tokens, or other MCPs. Gather pointers via local CLI beforehand. Policies allow external sources only; legacy local-route profiles and Second Brain aliases (`second-brain-gateway` / `second-brain-gateway-*`) are rejected.

## Starter Limits

Inspect `second-brain-gateway defaults` (or `--preset bounded-read-v2`). Defaults are starting baselines in abstract units — never copy lab polling rates to production. Generate a draft via `second-brain-gateway draft --spec "$PRIVATE/bindings.json" --out "$PRIVATE/policy.json"` (inactive until pinned/activated), keep any stricter owner bounds, and edit existing policies via copies with diffs.

In bindings use `"preset":"bounded-read-v1"` (or `"bounded-read-v2"` for `records`, parameterized `metrics/none`, `baselineWindow`, `text-v1` response redaction, and `logql-builder-v1`). Classify shared resources under `groups` as `observability`, `code`, `local`, or `other` (`local` in `draft` is allowed only for `records` and `metadata` denoting a locally reachable external service without vault access; forbidden for `metrics`, `logs`, `trace`). Keep `description`, plus `target` and `redact` where needed:

| kind | Binding fields |
|---|---|
| `metadata` | Fixed arguments only, e.g., `"target":"get_dashboard_panel_queries","values":{"uid":["delivery-flow"]}` |
| `metrics` | `queryMode:"templates"` (default) with `values`, `query`, `window`, `stepField`, `stepSeconds`/`stepRange`; or v2 `queryMode:"none"` with non-empty `scopeFields`, `window`, optional `stepField` (`5..86400`), and optional `baselineWindow` |
| `logs` | `query` (templates) or v2 `queryMode:"builder"` with `queryField`, `queryBuilder` (`logql-builder-v1`), `window`, optional `scopeFields`/`baselineWindow`, and `rowsField` |
| `records` | v2 only (`queryMode:"none"`): required non-empty `scopeFields`, optional `window` (and `baselineWindow` when `window` is set), `rowsField` (`1..100` preset; required when `values`/`tokens` has `page`/`cursor`/`offset`); no `query`, `queryField`, `queryBuilder`, `lines`, or `step*`. Preset: `cost=2`, `timeout=15`s, `maxBytes=131072`, `windowSeconds=2678400`, `rows=100` |
| `trace` | `window` (optional `baselineWindow` in v2), `traceField` requiring full ID |
| `code` | `lines` without `count`, `shaField` requiring full SHA, exact paths and repo in `values` |

In `bounded-read-v2`, set root `"policyVersion":"bounded-read-v2"` and per-rule `kind`, `queryMode` (`none`, `templates`, `builder`), `responseFormat` (`"json"` or `"text"`), `textFields` (<= 32 paths e.g. `["data[].line"]`, `"json"` only), and `redactText` (`ruleset: "text-v1"`, 11 categories with explicit `PII_IP`, `customKeyNames`, `nationalIdProfiles`, `preserveHexIds`, `maxDepth`, `maxDecodedBytes`).

- **`scopeFields`:** required non-empty for `metrics/none` and `records/none`; keys must appear in `values` or `tokens`, be unique, exclude `""`, `*`, `.*`, and stay disjoint from `optional`, `stepField`, `rows`, `lines`, `window`, `baselineWindow`, `query`, `queryField`, and pagination keys. Use explicit `values` for closed object sets (`tokens` format alone never proves authorization). Full `records` pages without explicit end (`hasMore: false`/`incomplete: false`/empty `nextCursor`) or with `hasMore: true`/`incomplete: true`/non-empty cursor set `_meta["second-brain/incomplete"] = true` without altering `structuredContent`.
- **`stepField` / `stepRange` (v2):** `metrics` in v2 allow `5..86400`s (`stepSeconds` or `stepRange: {"minimum": 5, "maximum": 86400}`; v1 max `1800`). `stepField` must stay disjoint from `optional`, `scopeFields`, `tokens`, `query`, and window bounds, with `stepSeconds` XOR `stepRange`. Legacy `metrics/templates` without `stepField` get `stepReviewRequired: true` in `lint` `limits[tool]`.
- **`baselineWindow` (v2):** allowed in `RuleV2` for `metrics`, `logs`, `records`, `trace` only when `window` is set; independent field names, `format` (`utc`, `seconds`, `milliseconds`), `1..2678400`s. Both endpoints must be required together or both listed in `optional` (`dependentRequired`). Aliases/templates for one `target` cannot widen `baselineWindow.seconds` or relax requiredness; `Profile.manifest()` sets `maxWindow` to `max(window, baselineWindow)`.
- **`logql-builder-v1`:** defines `format: "json" | "raw"` (`"raw"` omits `| json` and filters for unstructured streams), `fixedLabels` (`1..16`), `allowedServices`, `allowedFilters`, and `requiredFilters`. `tools/list` exposes only `service` and `filters` (hiding raw `logql` and `fixedLabels`).

Verify that templates and scopes genuinely restrict queries, nested windows, variables, and expensive calls; tool names and classes do not prove safety.

## Policy Authoring

Store profiles in `$PRIVATE`. Put only the `server` object in `server.json`. For `stdio`, use absolute `command`, `args` array, optional absolute `cwd`, and `env` mapping env-var names (`{"TOKEN":"APPROVED_TOKEN_ENV"}`); never put secrets in URLs or CLI args.

For `Streamable HTTP` (JSON and SSE), allowed keys are `url`, `bearerEnv`, `headerEnv`, `sessionHeader`, `caBundle` (`trust_env=False`, `follow_redirects=False`, no 3xx, URL query/fragment/credentials; plain HTTP loopback-only):

- `headerEnv`: `{"Header-Name": "ENV_VAR"}` (RFC 9110 `tchar` names <= 64 chars, case-insensitive unique, excluding `Authorization`, `Host`, `MCP-Session-Id`, etc.; values printable ASCII `0x20..0x7E`, no edge whitespace or CR/LF/NUL).
- `sessionHeader`: header carrying generated `secrets.token_hex(16)` (32 hex chars, fixed per `(serve, source)` and rotated per `discover`); each call opens a fresh cookie-free connection.
- `caBundle`: absolute path without `..` or NUL to a regular PEM file (system symlinks resolved; invalid PEM, untrusted CA, or host mismatch fails immediately as `upstream` with no TLS fallback). `bearerEnv` and `sessionHeader` values are scrubbed from plans, logs, caches, and responses (echoing them fails as `upstream`).

If authorized to connect, run `second-brain-gateway inspect --server "$PRIVATE/server.json" --out "$PRIVATE/fields.json"`, then confirm semantics, units, filters, optional args, and redaction with the owner or docs (never auto-allow all tools). Check `readOnlyConflicts` and `reason`: `readOnlyHint=false` or `destructiveHint=true` triggers `read_only_conflict` — drop that binding rather than hand-editing the snapshot.

Example policy (substitute real card ID and agreed scopes; `group` caps concurrency, RPM, and weighted 60s units across processes sharing the state dir; `sessionUnits` defaults to `180`, rejecting `null`; `environmentSessionUnits` + `--session-units N` cap per-`serve` usage and finite limits are required for `subagent` mode with `max_cost <= environmentSessionUnits[env] <= sessionUnits`; restarts do not reset group quotas):

```json
{
  "profile": "sample",
  "sessionUnits": 100,
  "environmentSessionUnits": {"delivery": 60},
  "groups": {"observability": {"concurrency": 1, "perMinute": 12, "unitsPerMinute": 24}},
  "sources": {
    "logs": {
      "group": "observability",
      "server": {"url": "https://logs.example.test/mcp", "bearerEnv": "LOGS_READER"},
      "tools": {
        "events": {
          "target": "find_events",
          "description": "Build events. UTC, up to 5 minutes, max 20 rows.",
          "cost": 4, "timeout": 10, "maxBytes": 32768,
          "values": {"service": ["assembly"]},
          "window": {"start": "from", "end": "until", "seconds": 300},
          "rows": {"field": "limit", "maximum": 20},
          "redact": ["token", "authorization"]
        }
      }
    }
  },
  "environments": {"delivery": ["logs__events"]}
}
```

- Source, group, and profile keys: `^[a-z][a-z0-9-]{0,31}$`; `source__operation` <= 64 chars. `second-brain-gateway` and `second-brain-gateway-*` are forbidden as source keys, commands, or `__` components of `target` (`local_source`). `environments` IDs (`^[A-Za-z0-9_-]{1,80}$`) expose operation subsets.
- Listed request fields are required; `optional` may relax only `values`, `integers`, `tokens`, or `baselineWindow` (both endpoints together), never `scopeFields`, `stepField`, main `window`, source selector, or row cap. Parameterless tools require `"noArguments":true`; unknown keys and nested objects are rejected.
- `tokens` supports `id`, `sha` (40 lowercase hex), or `trace` (32 hex). Code rules fix repo, paths, SHA, and `"lines":{"start":"start_line","end":"end_line","count":60}` (inclusive).
- `window`/`baselineWindow` accept UTC `Z` (up to 9 fractional digits) or `format` `milliseconds`/`seconds`. PromQL/LogQL templates allow safe `<<id>>`, `<<sha>>`, `<<trace>>` only inside string filters (never operators, ranges, regexes, or metric names).
- `redact` strips JSON keys at any depth (v1 rejects unstructured text if `redact` is non-empty; v2 adds `textFields`, `responseFormat: "text"`, and `redactText` `text-v1`), reporting `_meta["second-brain/redactions"]` (preserved on cache hits), `_meta["second-brain/incomplete"]`, and `_meta["second-brain/warning"]` (`accounting_failed`). Keep `cacheSeconds` off unless safe to reuse.

## Verification

```sh
second-brain-gateway lint --config "$PRIVATE/policy.json"
second-brain-gateway pin --config "$PRIVATE/policy.json" --out "$PRIVATE/review.lock"
second-brain-gateway check --lock "$PRIVATE/review.lock" --environment delivery --cases "$PRIVATE/cases.json"
```

`lint` (v2 emits `windowSeconds`/`baselineWindowSeconds` in `limits[tool]` and `stepReviewRequired` if applicable) and `check` run locally; `pin` fetches catalogs without calling tools (if offline, use `lint` + existing lock). Keep `review.lock` private and verify route/field diffs explicitly. Include allow cases, out-of-bounds deny cases (`expectReason`), and v2 `redactionCases` (`clean()` -> `redactionDecisions`), and note `incomplete` when `rows.maximum` or `_meta["second-brain/incomplete"]` is reached:

```json
{"cases":[
  {"tool":"logs__events","arguments":{"service":"assembly","from":"2026-01-01T10:00:00Z","until":"2026-01-01T10:01:00Z","limit":5},"expect":"allow"},
  {"tool":"logs__events","arguments":{"service":"assembly","from":"2026-01-01T10:00:00Z","until":"2026-01-01T18:00:00Z","limit":5},"expect":"deny","expectReason":"window"}
]}
```

## Updates and Binding

1. On `gateway/stale_profile`, run `second-brain-gateway status --vault "$VAULT"` in an admin session and compare path, state dir, environment ID, and `--revision` against `active` (`revision` also drives `pause`). Never wipe DBs or switch state dirs to clear a failure; restart sessions only after verification and approved edits.
2. On upstream service updates, re-inspect catalogs, review only affected permissions, create a new lock via `pin`, verify via `check`, and retain the old lock for rollback. Migrating away from a vault-including profile requires stopping old sessions, backing up config/state, dry-running on a copy, and deploying a pure external policy.
3. On `group_busy`, keep the same group and wait out in-flight slots, 60s windows, and cooldowns (applies to rollbacks too); never rename a source to bypass quotas.
4. On `gateway/session_budget`, `gateway/budget`, `gateway/cooldown`, `gateway/paused`, or `gateway/accounting_failed`, stop affected reads immediately and return partial results with the reason — never restart `serve` or subagents or switch sources.
5. If `bindingRequired=true` and an old DB lacks a path, verify the prior vault path via backup and `active`, then re-activate the saved lock with `--revision "$OLD" --previous "$OLD"`; stop if the vault moved or matches ambiguously.

### Legacy Profile After macOS Reboot

Modern bindings verify volume UUID, path, and inode; without UUID, `st_dev` is used (`--previous-device` unavailable). If `st_dev` is unchanged, normal `--previous "$OLD"` suffices. If `st_dev` changed, confirm volume, saved path, inode, and prior `N` from backups (never guess), test `status --vault "$VAULT" --previous-device "$N"` on a copy, verify `active` when `bindingRequired=true`, activate with `--previous "$OLD" --previous-device "$N"`, re-check status/pauses/revision without `--previous-device`, update client config, and test an allowed read.

## Activation and Rollback

Use `REV` from `pin`. When replacing, pass `--previous "$OLD"` to `activate` and `--replace` to `client`. All bindings of one vault share one `--home` and active revision. Use `--name second-brain-gateway-<slug>` for multiple environments in one separate project, and `--environment=-qa` for IDs starting with `-`. Save prior revision and environment ID and rehearse in a separate state dir first:

```sh
second-brain-gateway activate --vault "$VAULT" --lock "$PRIVATE/review.lock" --revision "$REV"
second-brain-gateway client --environment delivery --revision "$REV" --out "$PRIVATE/change.json"
```

Additional `client` flags: `[--mode separate|subagent] [--client claude|codex|antigravity] [--name SERVER] [--agent-name AGENT] [--session-units N]`.

- `--mode separate` (default): emits `{"changes":[...]}` with `second-brain-gateway` (pass distinct `--name` for multiple environments).
- `--mode subagent --client claude` (`isolated_subagent`): emits `changes: []` and `.claude/agents/<agent-name>.md` (`omitClaudeMd: true`, closed `tools`/`disallowedTools`), leaving `.mcp.json` untouched; requires finite `sessionUnits`/`environmentSessionUnits`/`--session-units`.
- `--mode subagent --client codex|antigravity` (`role_subagent` / `shared_workspace_subagent`): available at owner discretion for `--project` (including vault root; `--user` rejected) with explicit plan/diagnostic warnings (`shared_parent_permissions`, `hook_fallback_risk`, `unverified_client`, `files_only`); requires finite `sessionUnits`/`environmentSessionUnits`/`--session-units` (`--allow-unverified-subagent` kept for compatibility).

`client` writes a `0o600` change plan exclusively for [client setup](../../brain-environment/references/clients.md#unified-connection). Verify `plan`, run authorized `apply --plan`, keep the receipt (see [transactional rollback](../../brain-environment/references/clients.md#rollback)), pass env vars per client rules (`${VAR}` only where supported in project scope), and inspect the client's visible `source__operation` catalog. Never confuse client entry revisions with policy revisions.

On replacement, older `serve` processes lose access. To roll back an external profile, re-activate `$SECOND_BRAIN_GATEWAY_HOME/$OLD.json` (default state dir `~/.local/state/second-brain/gateway`) with its revision and `--previous "$REV"`, restore the client config from its receipt, and restart the session. For a first install, pause reads if needed, revert the client file, and close the session without deleting history, keys, or other profiles. Returning to a legacy local-server profile requires separately reinstalling the older version and restoring backups on owner request; the current version rejects it.
