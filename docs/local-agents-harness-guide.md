---
type: doc
schema_version: 1
updated: 2026-12-31
status: implemented
---

# Практическое руководство по локальным агентам, KV-кэшу и Handoff (Harness Guide)

Практическая инструкция по настройке локальных моделей и ИИ-клиентов (Antigravity, Codex, Claude Code) поверх Second Brain (`context-bundle`, `record_get(compact=true, max_chars=9000)`, `personalization context`, `brain-delegate`, `brain-dev`, `brain-gateway`). Основана на [ТЗ мультиагентного режима и ситуативных навыков](multi-agent-context-skills-spec.md) и [ТЗ исследования на Apple M5 Pro 48 ГБ](local-agent-research-spec.md).

---

## 1. Приоритеты клиентов и границы изоляции

| Приоритет | Клиент и профиль | Целевой режим и файлы | Обязательные предупреждения и защитные меры |
|---|---|---|---|
| **Приоритет 1** | **Antigravity + локальные модели** (`Q4`, `MG`, `IK`, `QD` на Apple M5 Pro 48 ГБ) | • Внешние MCP (Gateway): `shared_workspace_subagent` (`.agents/mcp_config.json`, запись `PreToolUse` в `.agents/hooks.json`, фильтр `.agents/hooks/<name>.py`).<br>• Разработка кода: выделенный внешний `git worktree` + свежий контекст Worker/Challenger. | Обязательны предупреждения: `shared_parent_permissions`, `hook_fallback_risk`, `unverified_client`, `files_only`. Проектный хук не защищает при сбое или удалении в основном окне; `files_only` не доказывает живые права клиента. |
| **Приоритет 2** | **Codex** | `role_subagent` (`.codex/config.toml` + `.codex/agents/<name>.toml`). | Обязательны предупреждения: `shared_parent_permissions`, `files_only`. Роль наследует права и MCP родительского окна (`sandbox_mode="read-only"` и `approval_policy="never"` сами по себе не изолируют от родителя). |
| **Эталон (Reference)** | **Claude Code** | `isolated_subagent` (`.claude/agents/<name>.md`, `omitClaudeMd: true`, закрытый список `tools` / `disallowedTools`, встроенный `mcpServers`). | Жёсткая изоляция инструментов без правки корневого `.mcp.json`. Используется как эталонный режим для Gateway R3.4 и сопоставимых проверок. |

### Адаптивный выбор топологии (`A0/A1` vs `A2/A4`)

- **По умолчанию — один агент (`A0`/`A1`):** поиск фактов, правка одной карточки, расчёт OKR/плана, разбор Inbox, последовательные проверки (`A1` допускает до `2` параллельных read-only чтений одним агентом).
- **Эскалация в Orchestrator–Worker (`A2`/`A4`) только при наличии триггера:**
  1. Кросс-системное расследование инцидента (Second Brain + внешняя телеметрия Gateway + код по `SHA`).
  2. Независимый параллельный сбор свидетельств (например, метрики/инфра против логов/трасс).
  3. Разработка кода из задачи Second Brain во внешний Git / `git worktree` (Worker + независимый Challenger).
  4. Защита контекста и KV-бюджета локальной модели от шумных логов сборки, тестов и длинных трасс.

---

## 2. Локальные модели на Apple M5 Pro (48 ГБ) и дисциплина конкурентности

### Кандидаты и движки инференса ([манифест](local-agent-research-manifest.json))

| Код | Модель / ревизия | Размер весов | Движок по умолчанию | Примечания по запуску на 48 ГБ |
|---|---|---:|---|---|
| **`Q4`** | `Qwen4-35B-A3B` (`mlx-community/Qwen4-35B-A3B-oQ4e-mtp`) | ~35,2 ГБ | **`oMLX`** | Включать `ssd_ngram_offload: true`; начинать с контекста `8K–32K` при строгом резерве ОС `>= 10 ГБ`. |
| **`MG`** | `Muse-Glimmer-1.5-30B` (`meta-models/Muse-Glimmer-1.5-30B-ExecuTorch`) | ~16,3 ГБ | **`muse-inference`** | `metal-int4-text/`; комфортный запас памяти под KV-кэш `32K` и быстрый перебор инструментов. |
| **`IK`** | `Inkling-2-Mini` (`thinkingmachines/Inkling-2-Mini`) | ~20,2 ГБ | **`Splash`** | Следить за глубиной рассуждения (`secondary_effort: minimum_if_supported` на простых шагах). |
| **`QD`** | `Qwen3.8-27B` (`mlx-community/Qwen3.8-27B-4bit`) | ~16,1 ГБ | **`MLX-LM`** | Базовый плотный 4-bit ориентир с `reasoning_effort: medium/low`. |

### Лимит конкурентности и защита от swap

- **Конкурентность генерации: `1` в базе, максимум `2`.** На объединённой памяти `48 ГиБ` (`16–35 ГБ` веса модели + `>= 10 ГиБ` запас ОС и клиента) одновременные генерации быстро вызывают вытеснение Metal-буферов и рост `swap > 1 ГиБ`.
- Предпочитайте **параллельный I/O инструментов (`A1`)** и **последовательную очередь генерации (`A2`)** между Orchestrator, Worker и Challenger.
- При росте `swap > 1 ГиБ` (относительно старта и сохранении 30 с) или критическом давлении памяти — немедленно снижайте контекст/конкурентность до `1` и сбрасывайте лишние ветки.
- **Контрольные бюджеты на эпизод:** контекст одного хода `<= 32 768` токенов (резерв генерации `4 096`), суммарно по ролям `<= 262 144` входных / `<= 16 384` выходных токенов, `<= 32` вызовов модели, `<= 56` вызовов инструментов и `<= 600 КиБ` текста инструментов.

---

## 3. Изоляция кода через `git worktree` (Control Plane vs Execution Plane)

- **Control Plane (`Second Brain`):** хранит только цели, задачи, решения, `environment/v1`, `analysis/v1`, словарь и ситуативные навыки. Исходный код, сборки, тесты и временные кэши **никогда** не хранятся внутри хранилища.
- **Execution Plane (внешний Git + `git worktree`):** для каждой задачи из Second Brain создаётся изолированный worktree вне каталога vault с фиксацией `repoPath`, `worktreePath`, `branch` и точного `baseSha` (`git status --short --branch` → `git rev-parse HEAD` → `git worktree add -b ...` → после приёмки `git worktree remove ...`).

Полные команды `git worktree` и чек-лист 5-этапного цикла «задача → worktree → Worker → Challenger → фиксация по подтверждению владельца» приведены в [brain-dev](../.agents/skills/brain-dev/SKILL.md) и [dev-loop.md](../.agents/skills/brain-dev/references/dev-loop.md#2-execution-plane-setup-git-worktree).

---

## 4. Пятиблочный KV-префикс, анти-prefill и замер `TTFT` / Cache Hit

### Стабильный порядок 5 блоков префикса KV-кэша

Чтобы локальные движки (`oMLX`, `muse-inference`, `Splash`, `MLX-LM`) переиспользовали вычисленный KV-кэш на каждом шаге эпизода, порядок блоков **строго фиксирован**:

```text
[1. Неизменный системный/ролевой промпт]
 → [2. Отсортированные JSON-схемы инструментов и SERVER_INSTRUCTIONS]
 → [3. Выбранные ситуативные навыки (<= 2–3 статических тела, порог ядра <= 4)]
 → [4. Иммутабельный Handoff-брифинг (заморожен при старте Worker/Challenger)]
 → [5. Append-Only журнал ходов (новые наблюдения дописываются строго в хвост)]
```

**Обязательные правила префикса:**
1. Не пересортировывать схемы инструментов и не менять системный блок/Handoff в середине эпизода.
2. Не переписывать ранние ходы задним числом; при переходе к **Challenger** или смене задачи открывать **новый чистый контекст**.
3. **Вытеснение по ссылкам (Reference-Based Eviction):** старые крупные ответы инструментов в хвосте сводить к компактной ссылке (`path:start-end`, `sha`, `query_id`, ключевые метрики) либо изолировать шумные циклы в Worker.
4. **Stop-on-Repeat:** немедленно останавливать ветвь после **3 одинаковых вызовов** инструмента без новых подтверждённых фактов.
5. **Бюджетное чтение карточек:** вместо неограниченного вызова используйте `context-bundle` / `handoff` CLI и `record_get(compact=true, max_chars=9000)` (или `line_start`/`line_end`, `section`), а в CLI — `show ID --brief` и `read PATH START END --numbered`.

### Что измерять в `oMLX` / `muse-inference` / `Splash` / `MLX-LM`

Для каждой пары прогонов (`baseline` vs `context-bundle + compact`) фиксируйте:
- **`TTFT` (Time To First Token):** отдельно на первом ходе (холодный prefill блоков `1–4`) и медиана на ходах `2..N` (при попадании в KV-кэш).
- **KV Cache Hit Rate:** доля `cached_prompt_tokens / total_prompt_tokens` (сколько входных токенов переиспользовано vs пересчитано).
- **Суммарные `prefill`-токены и объём инструментов:** проверяйте удержание инструментов в пределах `<= 600 КиБ` на эпизод и отсутствие лишних повторных чтений одной и той же карточки.
- **Память и `swap`:** пиковое выделение Metal/процесса и дельта `swap` раз в секунду (`<= 1 ГиБ`).

---

## 5. Практические шаблоны Handoff (`context-bundle` + `record_get`)

### Шаг 1. Сбор компактного брифинга в Control Plane

```sh
# 1. Получить структурированный брифинг в пределах 8 500 байт (без People/, Owner.md, Inbox/)
second-brain --vault "$VAULT" --json context-bundle --stdin <<'JSON'
{
  "target": {"kind": "task", "id": "t-api-timeout"},
  "operation": "prepare",
  "purpose": "owner",
  "includeGlossary": true,
  "maxBytes": 8500
}
JSON

# 2. Если на шаге 1 вернулись when-кандидаты — оценить условия и получить selected в 1 вызов
second-brain --vault "$VAULT" --json handoff --stdin <<'JSON'
{
  "target": {"kind": "task", "id": "t-api-timeout"},
  "operation": "prepare",
  "selectionRevision": "<64-hex-revision>",
  "votes": {"<binding-uuid>": "yes"},
  "maxBytes": 8500
}
JSON
```

При работе через локальный MCP-клиент для адресного чтения длинных карточек используйте `record_get(id="...", compact=true, max_chars=9000)` (возвращает `sections`, `revision`, `body_start` и курсор `nextStart`/`nextSection` без раздувания контекста), а для локального подбора методик — `personalization_read(action="context_candidates" / "context_resolve" / "context_verify")`.

### Шаг 2. Структура Handoff и шаблоны ролей

Итоговый иммутабельный Handoff JSON (`<= 8 500–12 000` Б UTF-8) формируется строго по Allowlist (`handoffVersion`, `taskRef`, `goalAndCriteria`, `executionTarget`, `resolvedSkills`, `verifiedContext`, `verificationRequirements`, `prohibitions`):

- **Разработка (`git_worktree`):** `executionTarget` задаёт внешний `repoPath`, `worktreePath`, `branch` и `baseSha`, `resolvedSkills` содержит до `2–3` методик — канонический JSON см. в [handoff.md (Example A)](../.agents/skills/brain-delegate/references/handoff.md#example-a--software-development-handoff-json).
- **Внешний Gateway SRE (`gateway_r34`):** `executionTarget` ограничивается ровно `1` `environment`, источниками и окном UTC, а `resolvedSkills` **всегда `[]`** — канонический JSON см. в [handoff.md (Example B)](../.agents/skills/brain-delegate/references/handoff.md#example-b--external-gateway-sre-handoff-r34-json).
- **Шаблоны системных промптов `Worker` и `Independent Challenger`:** см. [handoff.md (§ 4)](../.agents/skills/brain-delegate/references/handoff.md#4-worker--challenger-prompt-templates).

---

## 6. Чек-лист двусторонней изоляции R3.4 и приёмки

- [ ] **1 вопрос = 1 окружение:** до делегирования локально проверены `source-context ID KEY --limit 5`, ревизия карточки окружения и `personalization context` ([brain-analyze](../.agents/skills/brain-analyze/SKILL.md#two-way-transfer-and-return-isolation-r34)).
- [ ] **Ноль приватного и методик наружу:** в Handoff/Gateway **отсутствуют** `People/` (вкл. `Directory/`, `Groups/`), `Settings/Owner.md`, `personal=true`, `Inbox/`, `Sources/Originals/`, история чата, секреты, а во внешний Gateway также не передаются тела и условия `personalization context` (`resolvedSkills: []`).
- [ ] **Соблюдение границ внутри сеанса:** во внешнем сеансе Gateway доступны только `источник__операция` одной привязки (никаких локальных файлов, CLI, shell, браузера, субагентов).
- [ ] **Стоп без обхода на лимитах:** при `gateway/session_budget`, `gateway/budget`, `gateway/cooldown`, `gateway/paused` или `gateway/accounting_failed` ветвь останавливается немедленно без автоповторов, перезапусков и смены источника ([brain-gateway](../.agents/skills/brain-gateway/SKILL.md#pause-or-denial)).
- [ ] **Недоверенный возврат и независимая проверка:** выводы Worker и Challenger считаются недоверенными данными; в Control Plane перепроверяются `SHA`, изменённые пути и команды, при зависимости от методики выполняется `personalization context verify`, а запись в Second Brain (`task`/`project`/`analysis/v1`) идёт **только после явного подтверждения владельца**.
