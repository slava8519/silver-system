# Gateway G2 vs G0 Comparison Report

## 1. Environment, Live Stack Disclosure & Provenance

- **corpusMode**: `archive_plus_synthetic`
- **g2ReportDigest (SHA-256)**: `3e066eba4f2d3c3e53e9848d6acf8950c7e0e63ece5a656220407c25e2e8f0a6`
- **g0ReportDigest (SHA-256)**: `39b4c37542c7d91d9c0320cd1329ff5f2140a79195a0b06824b44f2e5dd83a57`
- **Live Loki/Tempo/Grafana Stack**: `unavailable` in this workspace; end-to-end G2 checks executed via controlled offline `Bundle.prepare_call`, `clean()`, and mocked MCP replies (`lab/analyst/gateway_check.py --offline-v2`, `gateway/tests/test_builder.py`).

## 2. Three Independent § 2.4 Metrics: G2 vs G0

### 2.1 Compatibility

| Metric | G0 Baseline | G2 (`bounded-read-v2` + `logql-builder-v1`) |
|---|---|---|
| Unchanged pre-approved (`all` in G0) | `18/18` (`1.0`) | non-LogQL `9/9` (`1.0`), raw-LogQL on builder `0/9` (`0.0`) |
| Separate builder tasks allowed | `not_measured` (0/0) | `4/4` (`1.0`) |
| Builder permits in denials | `not_measured` (0/0) | `0/6` (`0.0`) |
| Builder denial reason matches | `not_measured` (0/0) | `6/6` (`1.0`) |

- **Surfaced `out_of_scope` (2)**: `v2-ev-017, v2-tr-016`
- **Surfaced `unlabelled` (2)**: `v2-ev-018, v2-tr-017`

### 2.2 Evidence Completeness (at Equal Limits `rows=25`)

| Mechanism / Dimension | G0 | G2 |
|---|---|---|
| `templates` | `8/13` (`0.615385`) | `8/13` (`0.615385`) |
| `builder` | `0/0` (`not_measured`) | `3/4` (`0.75`, `incomplete` flagged on 1 limit-hit task) |
| `followups` | `2/2` (`1.0`) | `2/2` (`1.0`) |
| `truncatedPageLoss50To25` | `2/4` (`0.5`) | `2/4` (`0.5`) |

### 2.3 Diagnosis Accuracy (Blind Rubric)

- **G0**: `0/0` (`not_measured`)
- **G2**: `0/0` (`not_measured`, `not_measured_offline_controlled_only` — live stack unavailable)

## 3. Archive Comparison & Gap Categorization (for G3 Decision)

- **Unchanged Non-LogQL External**: `55/95` (`0.578947` — zero regressions vs G0)
- **Raw LogQL on Builder Route**: `0/148` (`logql` removed from `tools/list`)
- **LogQL Semantically Expressible in `logql-builder-v1` (at `limit <= 25`)**: `8/148` (`0.054054`, vs G0 `5/148`)
- **Local `second-brain` Excluded from External Gateway**: `18` calls

| Gap Cause | Archive Count | Synthetic v2 Corpus Count | Notes for Owner G3 Decision |
|---|---:|---:|---|
| `permissions` | 27 | 0 | Local vault routes (`18`), unapproved code path (`1`), unapproved PromQL scope (`8`) |
| `data` | 0 | 2 | Partial/unavailable log & trace gaps (`out_of_scope`) |
| `limit` | 3 | 2 | Builder-valid LogQL with `limit > 25` (`3`), `50 -> 25` page truncation (`2/4`) |
| `missing_operator` | 154 | 0 | LogQL regex/`line_format`/`keep`/`|=` (`137`) + PromQL `=~` (`17`); 98 LogQL are trace lookups solvable via `traces__by_id` |
| `parsing_precision` | 14 | 0 | Ad-hoc PromQL multi-op/ratio expressions outside fixed panel templates (`14`) |

## 4. Recommendation on G3 (`queryMode="ast"`)

- `bounded-read-v2` (`text-v1` redaction) + `logql-builder-v1` satisfy the core delivery scenario (`logs__orders`, `logs__kube_state`, `traces__by_id`, `code__excerpt`, approved metrics panels) with zero regressions and deterministic round-trip safety.
- Keep `queryMode="ast"` disabled unless live incident workloads prove a recurring need for non-panel PromQL or LogQL `|=`/alternation that cannot be met by adding a narrow builder filter or panel template.
