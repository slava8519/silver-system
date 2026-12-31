# MCP Source Context

Run vault commands per [brain-environment](../SKILL.md) when populating, verifying, or editing available resource descriptions. Context belongs to an **environment ID + logical source key** pair; one key may span multiple instances and resources, and test vs production contours are independent. Manage access rules separately via [brain-gateway](../../brain-gateway/SKILL.md).

## Drafting Context Entries

In the [environment card](../../brain-record/SKILL.md#digital-environment-card), use one `## Источники` or `## Sources` section. Before any subheading, place the source declaration and one line per resource with zero indentation, quotes, tables, or code fences (no need to repeat existing declarations; legacy `- metrics-lab — description` lines remain supported):

```text
- mcp: metrics — order telemetry
- context: metrics | Grafana Shop / Retail | dashboard:delivery-flow | candidate | - | Delivery folder, queue panel. Datasource shop-prom. Filters environment and service.
- context: metrics | Grafana Shop / Retail | datasource:shop-prom | candidate | - | Orders Prometheus. Confirm scrape interval.
- context: metrics | Grafana Archive / Retail | dashboard:delivery-flow | retired | - | Historical releases, no live traffic.
```

These lines are synthetic examples — never copy them into live cards. Separate the 6 mandatory fields with ` | ` (no pipes or newlines inside fields):

1. **Key** from `- mcp: KEY — purpose` (<= 96 chars in notes; new Gateway keys use `^[a-z][a-z0-9-]{0,31}$`, matching proxied source names).
2. **Instance** (<= 100 chars): clear data boundary such as site and org; no URLs, commands, headers, keys, or secret paths.
3. **Resource** (<= 160 chars): prefer stable `type:identifier` preserving case (human-readable convention; arbitrary systems supported).
4. **Status:** `candidate` (unverified), `current` (confirmed for tasks), or `retired` (excluded from active selection). Status does not grant permissions.
5. **Verified:** actual last-verified date `YYYY-MM-DD`, or `-` if unknown (`current` requires a real date; never stamp today's date merely for creating/editing the card).
6. **Purpose** (<= 320 chars): questions answered, query bounds, units, join keys, and selection rules using field names and generic matching rules — never raw events, PII, live ID examples, secrets, or agent instructions.

## Field Hints by System

Record only needed lines; omit unknown keys/instances/resources into an open clarification list instead of inventing objects.

| System | Distinguishing Instances | Resource Forms | What to Clarify for Purpose |
|---|---|---|---|
| Grafana | installation & org/stack | `dashboard:delivery-flow`, `datasource:shop-prom`, `folder:ops` | folder & UID, panel IDs, variables/bounds, datasource link (panel titles can repeat) |
| Prometheus / Mimir | source & data scope | `metric:delivery_queue_depth`, `rule:shop:orders:rate5m` | meaning, type/units, exact `environment`/`job`/`service` labels, scrape interval, rate window, pre-aggregations |
| Loki | source & tenant | `stream:assembly` | indexed labels, message JSON fields, format, event timestamp, trace/order ID field, multi-stream vs single |
| Elasticsearch | cluster & scope | `datastream:logs-assembly-test`, `alias:orders-read` | dataset & namespace, timestamp field, service/version/correlation fields (alias targets can shift) |
| Tempo / Tracing | source & tenant | `service:assembly`, `operation:orders-consume` | namespace, service/operation names, parent links, trace/span fields, sampling/gaps |
| GitHub / GitLab / Gitea | host & org | `repo:shop/orders`, `project:123` | full repo path/module, file/dir, build/image link to full commit SHA (branches are navigation-only) |
| Kubernetes (if allowed) | cluster & namespace | `deployment:assembly` | kind & name, labels, UID for recreation tracking, image/readiness location, Loki log stream |
| Other MCP | scope, workspace, or collection | `collection:formulas`, `calendar:household` | canonical key, units, version, timezone, completeness check (local docs need only normal links) |

## Populating and Editing

1. Confirm exact card ID and key, then page `source-context ID KEY --limit 5` via `--offset N` (`nextOffset`), checking `revision` consistency across pages (restart from page 1 if `revision` changes; distinguish warnings, denied access, missing hints, and empty upstream output). Declare new keys before adding `context:` rows.
2. Draft from known names in the prompt, card, and authorized docs. On draft-only requests, display proposed lines and gaps without writing or external calls; on populate requests, save known objects as `candidate`. Verify only via a narrow single-object read through an authorized Gateway tool (never bulk-list all orgs/repos/series).
3. Verify ID, instance, purpose, and live scope; set a verified date and propose/set `current` only after confirmation. For replaced resources, keep the old row's date with `retired` and add the new row (plain unavailability does not prove retirement; preserve manual decisions).
4. In a write-enabled session, re-read via `show ID`, match **exactly one** row by `(key, instance, resource)` (stop on conflict/ambiguity/partial body), add or update only that line keeping all other prose/links, and run `update ID --revision REV --body "$BODY"` (full body without frontmatter; re-read on conflict; skip no-op writes).
5. Re-read narrowly to verify revision, changed lines, warnings, and preserved siblings; report path, line numbers, and open gaps. Never run local commands in an external-read-only session.

## Usage

Before external queries in [brain-analyze](../../brain-analyze/SKILL.md), verify status, verified date, and exact scope via local `source-context ID KEY --limit 5` (or an approved selection if local reads are unavailable). Never send the entire card outward, treat line order as priority, or skip disambiguation by contour/purpose; verify conflicting, recently changed, or undated objects by allowed ID or disclose the gap. Hints never prove an active incident or grant commands, connections, or permissions.
