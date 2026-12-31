"""Static opt-in registry of Layer B English starter packs (3 packs, 11 skills)."""

from __future__ import annotations

from typing import Any, Mapping, Sequence
import uuid

from .context_model import (
    COVERAGE_VALUES,
    MAX_OPEN_PROPOSALS,
    MAX_RECEIPTS,
    PROPOSAL_CHANNELS,
    context_digest,
    validate_binding_fields,
    validate_proposal_change,
    validate_skill_fields,
    validate_target_shape,
)
from .context_proposals import (
    ScopeResolver,
    compute_proposal_evidence_fingerprint,
    count_active_receipts,
    count_open_proposals,
    find_matching_open_proposal,
    preview_proposal,
    propose_change,
)
from .context_repo import ContextBook

STARTER_PACK_LANGUAGES: tuple[str, ...] = ("ru", "en")

_PACK_DEFS: tuple[dict[str, str], ...] = (
    {
        "id": "dev-workflow",
        "titleRu": "Процесс разработки",
        "titleEn": "Development Workflow",
        "descriptionRu": "Базовые инженерные методики: декомпозиция до правок, независимое ревью Challenger и безопасная эволюция контрактов.",
        "descriptionEn": "Core engineering methodologies: plan-first decomposition, independent Challenger review, and safe contract evolution.",
    },
    {
        "id": "sre-incidents",
        "titleRu": "Инциденты и SRE",
        "titleEn": "Incidents & SRE",
        "descriptionRu": "Доказательный разбор инцидентов по логам, метрикам и трассам, а также диагностика роста памяти и OOM (M1-M6).",
        "descriptionEn": "Evidence-based incident investigation across telemetry and memory growth / OOM diagnostics (M1-M6).",
    },
    {
        "id": "languages",
        "titleRu": "Языковые пакеты",
        "titleEn": "Language Packs",
        "descriptionRu": "Профили производственной безопасности и нативных проверок для Python, TypeScript/JS, Go, Rust, Java/Kotlin и SQL/PostgreSQL.",
        "descriptionEn": "Production safety rules and native verification gates for Python, TypeScript/JS, Go, Rust, Java/Kotlin, and SQL/PostgreSQL.",
    },
)

_SKILL_DEFS: tuple[dict[str, Any], ...] = (
    {
        "id": "dev-planning",
        "packId": "dev-workflow",
        "title": "Plan-First Engineering Decomposition",
        "group": "dev-planning",
        "operations": ("create", "prepare"),
        "coverage": "subtree",
        "purpose": "owner",
        "match": "when",
        "condition": "When formulating an implementation plan, decomposing a coding task, or scoping a minimal diff before editing files",
        "body": (
            "Scope & role: decompose an engineering task before editing any source file or schema.\n"
            "\n"
            "FORBIDDEN:\n"
            "- Editing files before locking down the plan, diff boundaries, and acceptance criteria.\n"
            "- Bundling unrelated refactors, renames, or opportunistic cleanups into the same change.\n"
            "- Measuring readiness by edited file count instead of verified observable behavior.\n"
            "\n"
            "REQUIRED:\n"
            "- Confirm the target repository/worktree, base commit SHA, affected modules, and public contracts.\n"
            "- Break work into minimal atomic steps, each paired with an explicit verification command or check.\n"
            "- List non-negotiable invariants (backward compatibility, privacy barriers, size/latency limits).\n"
            "- Explicitly declare out-of-scope files and primary regression risks before implementation begins.\n"
            "\n"
            "VERIFICATION GATE:\n"
            "- The plan states goal, touched file paths, exact repository test/lint/type-check commands, and stop conditions.\n"
            "- Every step traces directly to a Handoff requirement with zero invented assumptions or silent scope expansion."
        ),
    },
    {
        "id": "dev-review",
        "packId": "dev-workflow",
        "title": "Independent Challenger Review",
        "group": "dev-review",
        "operations": ("analyze",),
        "coverage": "subtree",
        "purpose": "owner",
        "match": "when",
        "condition": "When performing an independent review of a diff, worker output, or acceptance evidence before committing work",
        "body": (
            "Scope & role: audit a code diff and worker report in a fresh context without trusting self-reported summaries.\n"
            "\n"
            "FORBIDDEN:\n"
            "- Accepting claims like \"all tests pass\" without exact commands, counts, exit status, and test scope.\n"
            "- Approving changes with skipped checks, hidden stubs, silent fallbacks, or weakened assertions.\n"
            "- Expanding review scope into rewriting code directly or bypassing access/privacy restrictions.\n"
            "\n"
            "REQUIRED:\n"
            "- Reconcile actual `git diff` and base commit SHA against every Handoff requirement and `goalAndCriteria`.\n"
            "- Hunt for edge cases: invalid inputs, null/empty collections, concurrency races, resource leaks, and revision drift.\n"
            "- Verify zero leaked secrets, zero private vault paths (`People/`, `Settings/Owner.md`), and intact access boundaries.\n"
            "- Flag copy-pasted helpers or shadow hardcoded tables/enums that duplicate an existing single source of truth.\n"
            "- Anchor every finding to exact `path:line`, failure mechanism, and the concrete evidence required to close it.\n"
            "\n"
            "VERIFICATION GATE:\n"
            "- Native repository checks (tests, static types, linters) are run or independently verified on the final SHA.\n"
            "- Output ends with an explicit verdict (`accept` or `changes_required`), covered criteria, and remaining gaps."
        ),
    },
    {
        "id": "dev-contract",
        "packId": "dev-workflow",
        "title": "Safe Contract & Schema Evolution",
        "group": "dev-contract",
        "operations": ("change", "prepare"),
        "coverage": "subtree",
        "purpose": "owner",
        "match": "when",
        "condition": "When changing a public API, JSON/CLI/MCP schema, persisted data format, or versioned contract between components",
        "body": (
            "Scope & role: protect backward compatibility and data invariants when evolving schemas, APIs, or storage formats.\n"
            "\n"
            "FORBIDDEN:\n"
            "- Changing field types, requiredness, default values, or error codes without an explicit versioned contract.\n"
            "- Silently accepting unknown keys (`additionalProperties`) or overloading one key with conflicting old/new semantics.\n"
            "- Allowing partial writes on version/revision conflicts or failed integrity checks.\n"
            "\n"
            "REQUIRED:\n"
            "- Enumerate all consumers of the contract (CLI, MCP, Web UI, tests, persisted snapshots, and migrations).\n"
            "- Enforce strict boundary validation (`int` vs `bool`, UTF-8 byte limits, revision checks, deterministic serialization).\n"
            "- Provide an explicit schema version, read compatibility, or reversible migration and rollback path for breaking changes.\n"
            "- Update schema definitions, handlers, serialization, and contract tests together in one atomic verified change.\n"
            "\n"
            "VERIFICATION GATE:\n"
            "- Contract/architecture tests, static type checks, and legacy-fixture compatibility tests all pass with zero skips."
        ),
    },
    {
        "id": "sre-investigation",
        "packId": "sre-incidents",
        "title": "Evidence-Based Incident Investigation",
        "group": "sre-investigation",
        "operations": ("analyze",),
        "coverage": "subtree",
        "purpose": "owner",
        "match": "when",
        "condition": "When investigating production outages, error or latency spikes, or non-OOM restarts across logs, metrics, or traces",
        "body": (
            "Scope & role: perform evidence-driven root cause analysis of incidents without guesswork or false blame.\n"
            "\n"
            "FORBIDDEN:\n"
            "- Treating time correlation, branch name, or release tag as commit proof without the running executable SHA.\n"
            "- Treating a truncated or partial page (`incomplete=true`, row/byte cap) as proof that an event did not occur.\n"
            "- Retrying, looping, or switching sources after `gateway/session_budget`, `budget`, `paused`, `cooldown`, or accounting failures.\n"
            "\n"
            "REQUIRED:\n"
            "- Separate direct observations, testable hypotheses, and confirmed root causes backed by independent signals.\n"
            "- Record exact coordinates: environment, scope, UTC time window, units, step interval, and coverage boundaries.\n"
            "- Test at least one alternative explanation against a comparable control group or baseline window.\n"
            "- State exact localization limits and the next discriminating check whenever telemetry has gaps.\n"
            "\n"
            "VERIFICATION GATE:\n"
            "- Every causal claim cites 2+ independent evidence points or an explicit gap; SHA, `path:line`, and `incomplete` flags are verified."
        ),
    },
    {
        "id": "sre-memory",
        "packId": "sre-incidents",
        "title": "Memory Growth & OOM Diagnostics (M1-M6)",
        "group": "sre-memory",
        "operations": ("analyze",),
        "coverage": "subtree",
        "purpose": "owner",
        "match": "when",
        "condition": "When investigating RSS or heap growth, OOMKilled events, GC degradation, or memory restarts (M1-M6)",
        "body": (
            "Scope & role: distinguish true object retention from cache warmup, queue buildup, and allocator reserve (M1-M6).\n"
            "\n"
            "FORBIDDEN:\n"
            "- Declaring a memory leak from `RSS` rise alone, an `OOMKilled` event, or before warmup stabilizes and load drains.\n"
            "- Stitching process metrics across a restart boundary or substituting missing telemetry samples with zero.\n"
            "- Blaming a release version without separating load/mix changes, config drift, and retention-path evidence.\n"
            "\n"
            "REQUIRED:\n"
            "- Separate managed live heap (3+ comparable post-full-`GC` points per phase), allocator reserve, and native/external buffers.\n"
            "- Check alternatives: bounded cache plateau (M2), queue/in-flight buildup from slow downstream (M3), allocator fragmentation (M4).\n"
            "- Compare equal-load phases A/B plus drain/recovery; on partial rollouts compare old vs new replicas inside the same load cohort (M6).\n"
            "- When heap profiles or verified SHA are unavailable (M5), state the symptom and evidence ceiling without guessing the cause.\n"
            "\n"
            "VERIFICATION GATE:\n"
            "- M1/M6 leak verdicts cite heap-profile diffs with ownership chains and running SHA, or explicitly mark root cause unproven."
        ),
    },
    {
        "id": "lang-python",
        "packId": "languages",
        "title": "Python: Production Safety & Anti-Patterns",
        "group": "lang-python",
        "operations": ("analyze", "change", "prepare"),
        "coverage": "subtree",
        "purpose": "owner",
        "match": "when",
        "condition": "When the task touches Python code or tests (including sync/async logic, typing, I/O, or security)",
        "body": (
            "Scope & role: prevent recurring LLM defects, async stalls, and security bugs in Python code.\n"
            "\n"
            "FORBIDDEN:\n"
            "- Calling blocking I/O (`requests`, `time.sleep`, sync file/DB calls) directly inside `async def` coroutines.\n"
            "- Spawning fire-and-forget `asyncio.create_task()` without keeping a strong reference and handling exceptions.\n"
            "- Using mutable default arguments (`def f(x=[])`, `B006`), bare `except:`, or silent `except Exception: pass` (`E722`).\n"
            "- Interpolating f-strings into SQL or shell (`subprocess` with `shell=True`), or calling `pickle.loads`, `eval`, `yaml.load`.\n"
            "\n"
            "REQUIRED:\n"
            "- Manage files, sockets, locks, and DB transactions via `with` / `async with` context managers.\n"
            "- Annotate public function signatures without unchecked `Any`; keep target Python version compatibility (e.g., `from __future__ import annotations` for Python >= 3.9).\n"
            "- Narrow `try/except` to specific exception types and preserve causal tracebacks (`raise ... from exc`).\n"
            "\n"
            "VERIFICATION GATE:\n"
            "- Run repository checks: `ruff check` (including `B`, `ASYNC`, `S` rules where configured), `mypy`/`pyright`, and `pytest`/`unittest`."
        ),
    },
    {
        "id": "lang-ts-js",
        "packId": "languages",
        "title": "TypeScript / JS: Strict Types & Async Safety",
        "group": "lang-ts-js",
        "operations": ("analyze", "change", "prepare"),
        "coverage": "subtree",
        "purpose": "owner",
        "match": "when",
        "condition": "When the task touches TypeScript or JavaScript code or tests (including async, types, DOM, or API code)",
        "body": (
            "Scope & role: prevent type-safety bypasses, floating promises, and DOM/memory leaks in TypeScript and JavaScript.\n"
            "\n"
            "FORBIDDEN:\n"
            "- Silencing the compiler with `any`, unchecked `as TargetType`, `@ts-ignore`, or `!` on external API/JSON payloads.\n"
            "- Leaving floating promises without `await`, `return`, or `.catch()` (`@typescript-eslint/no-floating-promises`).\n"
            "- Using `innerHTML`, `dangerouslySetInnerHTML`, `eval`, or recursive object merges without blocking `__proto__`/`constructor`/`prototype`.\n"
            "- Mixing CommonJS `require` and ESM against package settings, or registering timers/effects/listeners without cleanup.\n"
            "\n"
            "REQUIRED:\n"
            "- Parse external boundaries (JSON, HTTP, IPC) from `unknown` using schema validators (`zod`) or explicit type guards; prefer discriminated unions over loose boolean flags.\n"
            "- Propagate `AbortController` to cancellable fetches/subscriptions and tear down handlers deterministically.\n"
            "- Render dynamic UI via safe DOM text APIs with deterministic effect dependency arrays.\n"
            "\n"
            "VERIFICATION GATE:\n"
            "- Run repository checks: `tsc --noEmit`, `eslint` (including `no-floating-promises`), and tests (`vitest`/`jest`/`node --test`)."
        ),
    },
    {
        "id": "lang-go",
        "packId": "languages",
        "title": "Go: Concurrency, Errors & Resource Lifecycles",
        "group": "lang-go",
        "operations": ("analyze", "change", "prepare"),
        "coverage": "subtree",
        "purpose": "owner",
        "match": "when",
        "condition": "When the task touches Go code or tests (including goroutines, context.Context, errors, or I/O)",
        "body": (
            "Scope & role: protect Go services from goroutine leaks, data races, dropped errors, and unclosed resources.\n"
            "\n"
            "FORBIDDEN:\n"
            "- Spawning a goroutine without a guaranteed exit path via `ctx.Done()`, channel close, or `sync.WaitGroup`.\n"
            "- Discarding errors (`_ = ...`), panicking in library packages, or replacing an incoming `ctx` with `context.Background()`/`TODO()`.\n"
            "- Concurrently reading/writing a shared `map` or slice without `sync.Mutex`/`RWMutex` or channel ownership.\n"
            "- Omitting `defer resp.Body.Close()` / `defer cancel()`, or closing a channel from the receiver side.\n"
            "\n"
            "REQUIRED:\n"
            "- Thread `ctx context.Context` as the first parameter across all I/O boundaries and set explicit network/client timeouts.\n"
            "- Wrap errors with `fmt.Errorf(\"...: %w\", err)` and inspect them via `errors.Is` / `errors.As`.\n"
            "- Guard typed-nil interfaces, check `rows.Err()` after SQL iteration, and stop every `time.Ticker`.\n"
            "\n"
            "VERIFICATION GATE:\n"
            "- Run repository checks: `go vet ./...`, `go test -race ./...`, plus configured `golangci-lint` (`errcheck`) and `goleak`."
        ),
    },
    {
        "id": "lang-rust",
        "packId": "languages",
        "title": "Rust: Ownership, Panics & Async Boundaries",
        "group": "lang-rust",
        "operations": ("analyze", "change", "prepare"),
        "coverage": "subtree",
        "purpose": "owner",
        "match": "when",
        "condition": "When the task touches Rust code or tests (including ownership, Result/Option, async, or unsafe)",
        "body": (
            "Scope & role: prevent production panics, async executor deadlocks, and unsound shortcuts in Rust code.\n"
            "\n"
            "FORBIDDEN:\n"
            "- Using `.unwrap()`, `.expect()`, `panic!()`, or unchecked slice indexing in production/library paths (`clippy::unwrap_used`).\n"
            "- Holding `std::sync::MutexGuard` or `RwLockGuard` across an `.await` point (`clippy::await_holding_lock`).\n"
            "- Running blocking `std::fs`, `std::thread::sleep`, or heavy CPU loops inside async tasks without `spawn_blocking`.\n"
            "- Introducing `unsafe { ... }` without a proven `// SAFETY:` invariant, or masking borrow-checker design issues with blind `.clone()`.\n"
            "\n"
            "REQUIRED:\n"
            "- Propagate failures with `?`, `Result`, and module-appropriate typed errors (`thiserror` for libraries, `anyhow` at binary boundaries).\n"
            "- Drop sync locks in a tight `{ ... }` block before `.await`, or use an async lock (`tokio::sync::Mutex`) when required.\n"
            "- Prefer borrowed slices (`&[T]`, `&str`, `Cow<'_, str>`) and checked bounds/arithmetic (`get()`, `checked_*`).\n"
            "\n"
            "VERIFICATION GATE:\n"
            "- Run repository checks: `cargo check`, `cargo clippy --all-targets -- -D warnings`, and `cargo test`."
        ),
    },
    {
        "id": "lang-jvm",
        "packId": "languages",
        "title": "Java / Kotlin: Null Safety, Coroutines & Resources",
        "group": "lang-jvm",
        "operations": ("analyze", "change", "prepare"),
        "coverage": "subtree",
        "purpose": "owner",
        "match": "when",
        "condition": "When the task touches Java or Kotlin code or tests (including null safety, threads, coroutines, or resources)",
        "body": (
            "Scope & role: protect Java and Kotlin code from NPEs, leaked I/O handles, and broken structured concurrency.\n"
            "\n"
            "FORBIDDEN:\n"
            "- Using Kotlin `!!` or consuming unannotated Java platform types (`T!`) without explicit null checks at the boundary.\n"
            "- Calling `runBlocking` on request-handler/event-loop/UI threads or launching background work in `GlobalScope`.\n"
            "- Swallowing `CancellationException` inside broad `catch (Exception)` blocks within `suspend` functions.\n"
            "- Leaving streams, JDBC connections, or HTTP bodies without `try-with-resources` (Java) or `.use { }` (Kotlin), or mutating unsynchronized `HashMap` across threads.\n"
            "\n"
            "REQUIRED:\n"
            "- Bind coroutines to a lifecycle `CoroutineScope` (`coroutineScope` / `supervisorScope`) and rethrow `CancellationException`.\n"
            "- Use `Atomic*`, `ConcurrentHashMap`, or `Mutex.withLock` for shared state; dispatch blocking I/O onto `Dispatchers.IO`.\n"
            "- Validate inbound DTOs, nullability, and collection bounds explicitly at public service boundaries.\n"
            "\n"
            "VERIFICATION GATE:\n"
            "- Run repository checks: `./gradlew test` or `mvn test`, plus configured analyzers (`detekt`/`ktlint`/`spotbugs`/`checkstyle`)."
        ),
    },
    {
        "id": "lang-sql",
        "packId": "languages",
        "title": "SQL / PostgreSQL: Safe Migrations, Indexes & Locks",
        "group": "lang-sql",
        "operations": ("analyze", "change", "prepare"),
        "coverage": "subtree",
        "purpose": "owner",
        "match": "when",
        "condition": "When the task touches SQL queries, indexes, execution plans, or PostgreSQL schema migrations",
        "body": (
            "Scope & role: prevent table locks, query plan regressions, and SQL injection in SQL / PostgreSQL workloads.\n"
            "\n"
            "FORBIDDEN:\n"
            "- Running `CREATE INDEX` or `DROP INDEX` on live tables without `CONCURRENTLY` and an explicit `lock_timeout`.\n"
            "- Executing long `ACCESS EXCLUSIVE` DDL without `SET lock_timeout`, or leaving `INVALID` indexes uncleaned after failed builds.\n"
            "- Building SQL via string concatenation/f-strings (or PL/pgSQL `EXECUTE` without `format('%I/%L')` and `USING`), using `SELECT *`, or running N+1 loops.\n"
            "- Writing non-sargable predicates (`WHERE LOWER(col) = ...`, `WHERE DATE(ts) = ...`) that disable B-tree index scans.\n"
            "\n"
            "REQUIRED:\n"
            "- Use parameterized queries (`$1`, `USING`) and explicit column lists on every read/write query.\n"
            "- Index foreign keys and align composite index column order with query filters (equality columns first, then range/sort).\n"
            "- Use keyset pagination instead of deep `OFFSET`, and keep `FOR UPDATE` transactions strictly bounded.\n"
            "\n"
            "VERIFICATION GATE:\n"
            "- Run configured migration linters (`squawk`/`sqlfluff`), migration dry-run, and `EXPLAIN (ANALYZE, BUFFERS)` on realistic data volume."
        ),
    },
)

_PACKS_BY_ID: dict[str, dict[str, str]] = {p["id"]: p for p in _PACK_DEFS}
STARTER_PACK_IDS: tuple[str, ...] = tuple(p["id"] for p in _PACK_DEFS)
_SKILLS_BY_ID: dict[str, dict[str, Any]] = {s["id"]: s for s in _SKILL_DEFS}


def _extract_verification_gate(body: str) -> str:
    marker = "VERIFICATION GATE:\n"
    idx = body.find(marker)
    return body[idx + len(marker) :] if idx >= 0 else ""


def _serialize_skill(skill: Mapping[str, Any]) -> dict[str, Any]:
    body = str(skill["body"])
    return {
        "id": str(skill["id"]),
        "packId": str(skill["packId"]),
        "title": str(skill["title"]),
        "group": str(skill["group"]),
        "operations": list(skill["operations"]),
        "coverage": str(skill["coverage"]),
        "purpose": str(skill["purpose"]),
        "match": str(skill["match"]),
        "condition": str(skill["condition"]),
        "body": body,
        "bodyBytes": len(body.encode("utf-8")),
        "verificationGate": _extract_verification_gate(body),
    }


def list_starter_packs(*, language: str = "ru") -> list[dict[str, Any]]:
    """Return all 3 starter packs and their 11 English skills with localized showcase metadata."""
    if language not in STARTER_PACK_LANGUAGES:
        raise ValueError("invalid_fields")
    by_pack: dict[str, list[dict[str, Any]]] = {p["id"]: [] for p in _PACK_DEFS}
    for skill in _SKILL_DEFS:
        by_pack[skill["packId"]].append(_serialize_skill(skill))
    title_key = "titleEn" if language == "en" else "titleRu"
    desc_key = "descriptionEn" if language == "en" else "descriptionRu"
    return [
        {
            "id": pack["id"],
            "title": pack[title_key],
            "titleRu": pack["titleRu"],
            "titleEn": pack["titleEn"],
            "description": pack[desc_key],
            "descriptionRu": pack["descriptionRu"],
            "descriptionEn": pack["descriptionEn"],
            "skills": by_pack[pack["id"]],
        }
        for pack in _PACK_DEFS
    ]


def starter_packs_catalog(*, language: str = "ru") -> dict[str, Any]:
    """Return full starter pack catalog summary (3 packs, 11 skills)."""
    packs = list_starter_packs(language=language)
    return {
        "status": "ok",
        "packs": packs,
        "totalPacks": len(packs),
        "totalSkills": sum(len(p["skills"]) for p in packs),
    }


def get_starter_pack_skills(
    *,
    pack_id: str | None = None,
    skill_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Select starter pack skills by exclusive pack_id or skill_ids sequence."""
    if (pack_id is not None) == (skill_ids is not None):
        raise ValueError("invalid_fields")
    if pack_id is not None:
        if not isinstance(pack_id, str) or pack_id not in _PACKS_BY_ID:
            raise ValueError("invalid_fields")
        return [_serialize_skill(s) for s in _SKILL_DEFS if s["packId"] == pack_id]
    if not isinstance(skill_ids, Sequence) or isinstance(skill_ids, (str, bytes)) or not skill_ids:
        raise ValueError("invalid_fields")
    seen: set[str] = set()
    selected: list[dict[str, Any]] = []
    for raw_id in skill_ids:
        if not isinstance(raw_id, str) or raw_id not in _SKILLS_BY_ID or raw_id in seen:
            raise ValueError("invalid_fields")
        seen.add(raw_id)
        selected.append(_serialize_skill(_SKILLS_BY_ID[raw_id]))
    return selected


def build_starter_pack_changes(
    skills: Sequence[Mapping[str, Any]],
    *,
    target: Mapping[str, Any],
    coverage: str = "subtree",
) -> list[dict[str, Any]]:
    """Build validated save_pair change payloads for selected starter pack skills."""
    if coverage not in COVERAGE_VALUES:
        raise ValueError("invalid_fields")
    norm_target = validate_target_shape(target)
    if isinstance(skills, (str, bytes)) or not skills:
        raise ValueError("invalid_fields")
    changes: list[dict[str, Any]] = []
    for raw in skills:
        skill = validate_skill_fields(
            {"title": raw.get("title"), "body": raw.get("body")},
            allow_id=False,
            allow_revision=False,
        )
        binding = validate_binding_fields(
            {
                "target": norm_target,
                "coverage": coverage,
                "operations": list(raw.get("operations", ())),
                "purpose": raw.get("purpose", "owner"),
                "match": raw.get("match", "when"),
                "condition": raw.get("condition"),
                "group": raw.get("group"),
            },
            require_skill_id=False,
            allow_id=False,
            allow_revision=False,
        )
        changes.append({"action": "save_pair", "skill": skill, "binding": binding})
    return changes


def plan_pack_proposals(
    book: ContextBook,
    changes: Sequence[Mapping[str, Any]],
    *,
    scope_resolver: ScopeResolver | None = None,
) -> dict[str, Any]:
    """Preview queue capacity and deduplication for a batch of pack save_pair changes."""
    if book.fatal:
        raise ValueError("damaged")
    if not book.control["enabled"] or not book.control["proposals"]:
        return {"status": "disabled"}
    if isinstance(changes, (str, bytes)) or not changes:
        raise ValueError("invalid_fields")

    open_count = count_open_proposals(book)
    planned: list[dict[str, Any]] = []
    seen_new_keys: set[str] = set()
    for raw_change in changes:
        norm_change = validate_proposal_change(
            raw_change, allow_existing_id=True, require_record_revision=True, now=book.now, require_future=True,
        )
        prev = preview_proposal(
            book, change=norm_change, audience="owner", without_personalization=False, scope_resolver=scope_resolver,
        )
        if prev.get("status") != "preview":
            return prev
        evidence_fp = compute_proposal_evidence_fingerprint(book, norm_change, scope_resolver=scope_resolver)
        already_proposed = find_matching_open_proposal(book, norm_change, evidence_fp, None) is not None
        dedup_key = context_digest([evidence_fp, norm_change])
        is_new = not already_proposed and dedup_key not in seen_new_keys
        if is_new:
            seen_new_keys.add(dedup_key)
        planned.append({
            "change": prev["change"],
            "previewRevision": prev["revision"],
            "evidenceFingerprint": evidence_fp,
            "alreadyProposed": not is_new,
        })

    new_needed = len(seen_new_keys)
    fits_queue = (open_count + new_needed) <= MAX_OPEN_PROPOSALS and (count_active_receipts(book) + len(planned)) <= MAX_RECEIPTS
    return {
        "status": "preview",
        "items": planned,
        "bookRevision": book.revision(),
        "needed": new_needed,
        "openProposals": open_count,
        "maxOpenProposals": MAX_OPEN_PROPOSALS,
        "fitsQueue": fits_queue,
    }


def propose_pack_changes(
    book: ContextBook,
    changes: Sequence[Mapping[str, Any]],
    *,
    scope_resolver: ScopeResolver | None = None,
    channel: str = "cli",
) -> dict[str, Any]:
    """Atomically pre-check MAX_OPEN_PROPOSALS and stage pack proposals onto ContextBook."""
    if channel not in PROPOSAL_CHANNELS:
        raise ValueError("invalid_fields")
    plan = plan_pack_proposals(book, changes, scope_resolver=scope_resolver)
    if plan.get("status") != "preview":
        return plan
    if not plan["fitsQueue"]:
        raise ValueError("queue_full")

    plan_book_rev = plan["bookRevision"]
    proposed: list[dict[str, Any]] = []
    for entry in plan["items"]:
        if book.revision() == plan_book_rev:
            preview_rev = entry["previewRevision"]
        else:
            prev = preview_proposal(
                book, change=entry["change"], audience="owner", without_personalization=False, scope_resolver=scope_resolver,
            )
            if prev.get("status") != "preview":
                return prev
            preview_rev = prev["revision"]
        res = propose_change(
            book,
            change=entry["change"],
            revision=preview_rev,
            request_id=str(uuid.uuid4()),
            audience="owner",
            without_personalization=False,
            scope_resolver=scope_resolver,
            channel=channel,
        )
        proposed.append(res)
    return {
        "status": "proposed",
        "items": proposed,
        "createdCount": int(plan["needed"]),
        "openProposals": int(plan["openProposals"]) + int(plan["needed"]),
        "maxOpenProposals": MAX_OPEN_PROPOSALS,
    }
