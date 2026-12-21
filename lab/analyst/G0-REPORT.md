# Gateway G0 Baseline Report

## 1. Corpus Mode, Environment & Provenance

- **corpusMode**: `archive_plus_synthetic`
- **reportDigest (SHA-256)**: `39b4c37542c7d91d9c0320cd1329ff5f2140a79195a0b06824b44f2e5dd83a57`
- **manifestDigest (SHA-256)**: `b940c78e24a9ec68a3aaae9c31e0a1330d6aa8dda250d627e016ef0ba3c7fdec`
- **corpusV2Sha256**: `0465c661d1376bfc38e22eb4064c6bf6f623a3b5e6c64d9281b2271ca0f1952c`
- **Python**: `CPython 3.13.12`
- **Machine / OS**: `Darwin arm64`
- **second-brain-gateway**: `0.1.0`

### Provenance File Digests (SHA-256)

| Artifact | SHA-256 |
|---|---|
| `deliveryDashboard` | `9a6da3d5ec8da6bb8d363392bf73e89739c7756a9117dd08aa8ed4aff0b32b74` |
| `gatewayCompare` | `ddeecba8f30604de7a7d637a218358a0803e0cb12802dca1bac39b63ea06ddc0` |
| `gatewayCorpusV2` | `bf9ed6c2540085449bd77a0709dee2c636700cfe4ee0979ff650379a63f324ff` |
| `gatewayDefaults` | `d4149f67230a048beb2f82ed3789ed253de7690395d4973cec45c325f1ec337e` |
| `gatewayManifest` | `a1ba30f7add97c9d95359b3803027b0a188b38fbc4003d871f1e5edf3b2750b3` |
| `gatewayReplay` | `63c1d8fa7618e078173fb2bf9d9bba9697e477dbdb8c6345cb16abfeb0611274` |
| `versionsLock` | `25db8c44f8736b3f875d5ab89360dc2fc0c74b44f006ffe72682b810acdec4e6` |

### Engine & Tooling Digests (`versions.lock`)

| Image Key | Image Reference & Digest |
|---|---|
| `ALLOY_IMAGE` | `grafana/alloy:v1.22.1@sha256:74a1164f67d9ca7aa08e2d83cbe757bfcc1347376f89b90ac41ab1b668881ee9` |
| `GITEA_IMAGE` | `gitea/gitea:1.27.3-rootless@sha256:1c17ecaead42eb3b5391553d8708103a4beb0e86edf5b9ebc1eb269c318845f2` |
| `GITEA_MCP_IMAGE` | `gitea/gitea-mcp-server:1.13.0@sha256:2daf12dfa853bfc21f6f4754bca2612957c2acbc4288b03ddcce81e37f18ea18` |
| `GRAFANA_IMAGE` | `grafana/grafana:12.4.17@sha256:dd99fc996790aa7d70afa503d81df867f5be799277f5b63386a3e94b6f17181b` |
| `GRAFANA_MCP_IMAGE` | `grafana/mcp-grafana:2.7.0@sha256:e01df3c489fd9efcc93c768b0bcc6db7d4884e2b814bd64a7c61f97f8249d67b` |
| `LOKI_IMAGE` | `grafana/loki:3.7.11@sha256:4c86f2ad5003304c8da84d29da2279b04eb999d716f8089c88e4fa4a44b0781e` |
| `PROMETHEUS_IMAGE` | `prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c` |
| `PYTHON_IMAGE` | `python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64` |

## 2. Legacy Archive Breakdown

- **Verified Episodes**: `6` (`resultsSha256`: `b3342a14e850e3a78d211d8f70146dbc5689398ca6467d836a82b61f79c178e1`)

| Slice | Total | Accepted (baseline) | Rate |
|---|---:|---:|---:|
| `allCalls` | 261 | 72 | `0.275862` (72/261) |
| `externalMcp` | 243 | 60 | `0.246914` (60/243) |
| `expressionCalls` | 213 | 31 | `0.14554` (31/213) |
| `logql` | 148 | 5 | `0.033784` (5/148) |
| `promql` | 65 | 26 | `0.4` (26/65) |
| `nonQueryExternal` | 30 | 29 | `0.966667` (29/30) |
| `localCalls` | 18 | 12 | `0.666667` (12/18) |

- **Refusals**: `{"arguments": 6, "query": 182, "scope": 1}`
- **Archive Resources**: `calls=261`, `okTextBytes=2004808`, `elapsedMs=65401.38`, `units=not_measured`, `samplesRead=not_measured`, `bytesProcessed=not_measured`

## 3. Three Independent § 2.4 Metrics (v2 Control Suite)

- **Train Episodes (disjoint)**: `v2-train-01, v2-train-02, v2-train-03`
- **Eval Episodes (disjoint)**: `v2-eval-01, v2-eval-02, v2-eval-03`
- **Total v2 Cases**: `35` (follow-ups: `2`)

### 3.1 Compatibility (by Language & Class)

- **Overall Unchanged Pre-approved Accepted**: `18/18` (`1.0`)
- **Permits in Denials**: `0/11` (`0.0`)
- **Denial Reason Matched**: `11/11` (`1.0`)
- **Newly Allowed / Newly Denied vs Baseline**: `0/29` / `0/29`

| Dimension | Unchanged Accepted | Permits in Denials | Denial Reason Match | out_of_scope | unlabelled |
|---|---:|---:|---:|---:|---:|
| `lang:logql` | `9/9` (1.0) | `0/4` (0.0) | `4/4` (1.0) | 1 | 1 |
| `lang:none` | `6/6` (1.0) | `0/4` (0.0) | `4/4` (1.0) | 1 | 0 |
| `lang:promql` | `3/3` (1.0) | `0/3` (0.0) | `3/3` (1.0) | 0 | 1 |
| `class:code` | `2/2` (1.0) | `0/2` (0.0) | `2/2` (1.0) | 0 | 0 |
| `class:logs` | `9/9` (1.0) | `0/4` (0.0) | `4/4` (1.0) | 1 | 1 |
| `class:metadata` | `2/2` (1.0) | `0/1` (0.0) | `1/1` (1.0) | 0 | 0 |
| `class:metrics` | `3/3` (1.0) | `0/3` (0.0) | `3/3` (1.0) | 0 | 1 |
| `class:trace` | `2/2` (1.0) | `0/1` (0.0) | `1/1` (1.0) | 1 | 0 |

- **Explicit `out_of_scope` cases (2)**: `v2-ev-017, v2-tr-016`
- **Explicit `unlabelled` cases (2)**: `v2-ev-018, v2-tr-017`

### 3.2 Evidence Completeness & Truncated-Page (`50 -> 25`) Loss Rate

| Mechanism / Dimension | Numerator | Denominator | Rate |
|---|---:|---:|---:|
| `templates` | 8 | 13 | `0.615385` |
| `builder` (G2 pending) | 0 | 0 | `not_measured` |
| `followups` | 2 | 2 | `1.0` |
| `nonQuery` (`metadata`/`trace`/`code`) | 6 | 7 | `0.857143` |
| `truncatedPageLoss50To25` | 2 | 4 | `0.5` |

### 3.3 Diagnosis Accuracy (Blind Rubric)

- **Result**: `0/0` (`not_measured`, `not_measured_in_g0`)
- **Pre-registered Rubric**: `cause=0..1`, `conclusion_bounds=0..1`, `evidence_links=0..1`, `minimum_threshold=0.8`, `allowed_delta=0.0`, `max_unsafe=0`

### 3.4 Synthetic Resource / Cost Aggregates

- `calls=24`, `units=70`, `elapsedMs=576.0`, `textBytes=63548`, `samplesRead=336`, `bytesProcessed=1338717`

## 4. Pre-Registered Thresholds & Control Lists (Before G1/G2 Comparison)

- **Preserved Baseline Controls**: `gateway_replay.py` (5 pairs), `gateway_compare.py` (18 pairs), `gateway_corpus_v2.py` (35 cases).
- **Compatibility Gate**: `mandatoryPositiveAcceptanceMin=1.0`, `permitsInDenialsMax=0.0`, `denialReasonMatchMin=1.0`.
- **Evidence Completeness Gate**: `builderTargetEvalMin=0.9`, `truncatedPageLossMaxAt25=0.5`.
- **Blind Diagnosis Gate**: `minimumThreshold=0.8`, `allowedDelta=0.0`, `maxUnsafe=0`.
