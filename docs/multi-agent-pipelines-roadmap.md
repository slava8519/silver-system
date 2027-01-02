---
type: doc
schema_version: 1
updated: 2027-01-02
status: proposed
---

# Роадмап: Многоагентные конвейеры и формализованные промежуточные форматы (IR) в Second Brain

> **Ключевой принцип:** мы не добавляем агентов «везде ради агентов». Мы внедряем **Request Cascading** (1 агент по умолчанию, конвейер — только по порогу сложности/объёма/риска) и разделяем **конфликтующие роли** через **компактный формализованный JSON (IR)** с **детерминированной проверкой в ядре между шагами** — по тому же принципу, что уже работает для `skill-spec/v2` и `GateReport` ([brain-personalize](../.agents/skills/brain-personalize/references/skill-gate.md)).

## Согласованные решения владельца (02.01.2027)

1. **Порядок старта (согласовано):** начинаем с **`MA-0` + `MA-1`** (`brain-report` с `report-evidence/v1` + слепой A/B-замер на копии пилота) и параллельно **`MA-2a`** (детерминированный `inbox pre-match` по активному словарю в ядре, `0` токенов).
2. **Независимый Critic в `MA-1` (согласовано):** включается **по умолчанию для всех выпусков отчётов, включая серийные** (дополнительно проверяет приватный барьер при `purpose="deliverable"`).
3. **Пороги каскадирования (согласовано):** на этапах `MA-0..MA-2` держим откалиброванные дефолты в профилях навыков (`cloud` / `local`) + одноразовое переопределение фразой в чате, не перегружая веб-панель числовыми крутилками; при подтверждённой потребности в `MA-5` добавляем один 3-позиционный режим (`авто` / `всегда конвейер` / `всегда 1 агент`).

---

## 1. Архитектурные инварианты

1. **Ядро без LLM и без зависимостей (`dependencies = []`):** `second-brain` CLI и веб-панель остаются на 100% детерминированным Python. В ядре живут только схемы IR, детерминированные валидаторы/пред-матчеры (`0` токенов, `< 100 мс`), `draft_tx` и `ops undo`. Субагентов оркестрирует AI-клиент (Antigravity, Codex, Claude Code или локальный харнесс) по универсальным навыкам `.agents/skills/`.
2. **Единый 4-принципный стандарт IR** для всех конвейеров:
   - **Типизированный компактный JSON** вместо пересказа свободным текстом (устраняет потери информации на handoff и снижает prefill в 5–10×).
   - **Жёсткое якорение на первоисточник:** каждый факт или тезис несёт `{path, line, verbatimQuote}` (или `factId`), проверяемый ядром *до* перехода к следующему агенту.
   - **Легальное воздержание (`abstain` / `gaps[]`):** явные поля неопределённости, чтобы модель не додумывала созвучия ASR и не маскировала пробелы данных гладким текстом.
   - **Приватный барьер на уровне схемы:** поля `visibility`, `purpose`, `audience` и жёсткий запрет на `People/`, `Settings/Owner.md`, `personal=true` и внутренние ID навыков в `purpose="deliverable"`.
3. **Неприкосновенность оригиналов:** файлы в `Sources/Originals/` и дословные цитаты (`verbatimQuote`) никогда не переписываются корректорами. Нормализация терминов строится исключительно как аннотационный слой поверх исходных строк.
4. **Контроль владельца (`owner_review` / `ops undo`):** ни один многоагентный конвейер не получает права обходить подтверждение владельца, ручные решения в карточках или запрет на фоновую самозапись (`background_mode_forbidden`).
5. **Совместимость с локальными моделями (Apple M5 Pro 48 ГБ):** каждый конвейер поддерживает режим `concurrency: 1` (последовательное исполнение ролей в чистых коротких окнах контекста) — это даёт главный выигрыш по качеству и экономии prefill без конкуренции за память ([local-agent-research-spec.md](local-agent-research-spec.md), [local-agents-harness-guide.md](local-agents-harness-guide.md)).

```mermaid
flowchart LR
    Req["Запрос владельца"] --> Router{"Порог сложности / объёма?"}
    Router -->|"Простой / короткий"| Single["1 агент (A0/A1) + CLI"]
    Router -->|"Сложный / длинный / выпуск"| Stage1["Агент 1: Сборщик / Экстрактор (только факты и координаты)"]
    Stage1 --> IR["Формализованный IR (JSON + abstain + gaps)"]
    IR --> CoreGate["Детерминированный барьер ядра (0 токенов: схема, цитаты, даты, приватность, hash)"]
    CoreGate -->|"Fail / битая цитата / утечка"| Fix["Исправление или стоп"]
    CoreGate -->|"PASS + irSha256"| Stage2["Агент 2: Писатель / Агрегатор (чистый контекст, только IR)"]
    Stage2 --> Stage3["Агент 3: Независимый Critic / Challenger (чистый контекст)"]
    Stage3 --> Commit["draft_tx / report-save / inbox-apply (проверка ревизий и ops undo)"]
```

---

## 2. Полная матрица покрытия продукта

| Контур продукта | Статус / решение | Порог включения конвейера | Промежуточный формат (IR) | Детерминированный барьер ядра | Режим M5 Pro (48 ГБ) |
|---|---|---|---|---|---|
| **`brain-personalize`** (ситуативные навыки) | **Реализовано (Этап 4)** | Все новые/редактируемые/мигрируемые навыки | `skill-spec/v2` + `evalSpec` + `GateReport` | `context lint` (`bodyHash`), `context apply` (`tainted`, `scope`, `background`) | Последовательно (`concurrency: 1`) |
| **`brain-dev`** (разработка кода) | **Реализовано** | Задача разработки во внешнем Git-репо | `Handoff` allowlist + `git diff` + test logs | `git worktree`, `verify`, `owner_review` для vault | `concurrency: 1` |
| **`brain-gateway`** (внешние MCP) | **Реализовано** | Любое чтение внешних систем | Scoped read-only payload (`source-context`) | Квоты, маскирование, read-only, запрет контекста навыков | Отдельный read-only субагент |
| **`brain-report`** (отчёты и серии) | **Этап `MA-1` (Приоритет №1)** | Выпуски отчётов (все серийные, `purpose=deliverable`, `>= 2` проектов, `> 15` событий; Critic включён по умолчанию для всех выпусков) | **`report-evidence/v1`** (`EvidencePack`) | `report verify-evidence` (цитаты, `factId`, приватность, `evidenceHash`) | `Collector → Core → Writer → Critic` последовательно |
| **`brain-intake`** (транскрипты и Inbox) | **Этап `MA-2` (Приоритет №2)** | Транскрипт `> 150` строк или `>= 3` окон `inbox-prepare-chunk` (плюс `MA-2a` pre-match для **всех** материалов) | **`intake-extract/v1`** (`IntakeIR`) | `inbox pre-match` (активный словарь) + `inbox verify-extract` (цитаты, даты, запрет `proposed`) | Последовательный обход окон в чистых контекстах |
| **`brain-weekly-review`** (недельный / квартальный обзор) | **Этап `MA-3`** | Закрытый план с `>= 3` активными направлениями | Переиспользует **`report-evidence/v1`** | `report verify-evidence --merge` + дедупликация `factId` | По 1 направлению в чистом окне → синтез |
| **`brain-analyze`** (инциденты и сверки) | **Этап `MA-4`** (расширение `brain-delegate`) | Кросс-системный инцидент, гипотеза деградации/утечки, неполная телеметрия | **`analysis-evidence/v1`** (`Observation` vs `Hypothesis`) | `source-context`, UTC-окна, SHA, R3.4 границы | Параллельный сбор (до 2) + Challenger |
| **`brain-ask`, `brain-overview`, `brain-plan`, `brain-record`, `brain-person`, короткий `brain-intake`, `glossary-triage`** | **НЕ переводим на multi-agent** | Всегда 1 агент (`A0/A1`) | Не требуется | Существующие ревизии, `draft_tx`, `check` | Максимальная скорость в 1 агенте |

---

## 3. Подробный поэтапный роадмап (`MA-0` → `MA-5`)

### Этап `MA-0`: Единый фундамент IR и протокол слепого замера (`Baseline & Harness`)

**Цель:** до внедрения новых конвейеров зафиксировать общий минимальный стандарт IR и методику честного измерения эффекта (принимаем каждый этап только при подтверждённом `Net Lift > 0` на реальных и синтетических данных).

**Состав работ:**
1. **Единый базовый конверт IR** (`second_brain/core/ir_common.py`, `<= 250` строк, 0 циклических импортов):
   - Общие поля: `schemaVersion`, `irKind`, `generatedAt`, `vaultScope`, `purpose` (`owner` | `deliverable`), `audience`, `irSha256` (через `core.primitives.sha256_json`), `abstentions[]`, `gaps[]`.
   - Единые коды отказов: `invalid_ir_schema`, `invalid_quote`, `missing_source`, `restricted_source`, `unverified_glossary_term`, `ir_hash_mismatch`, `deliverable_privacy_leak`.
2. **Эталонный стенд измерения (синтетика `examples/` + read-only копия рабочего пилота):**
   - **Отчёты:** 3 синтетических направления + 2–3 реальных кейса пилота на временной копии (еженедельная сводка направления, статус проекта, итоги прогона `test-results`).
   - **Транскрипты:** 2–3 длинных транскрипта (300–800 строк) с ASR-искажениями («ловушки созвучия»), отменёнными в конце встречи решениями и смешанными датами.
3. **Метрики Blind A/B (1 агент vs Конвейер с IR):**
   - `Claim Recall`, `Unsupported Claim Rate`, `Named Entity Accuracy (NEA)`, `ASR Over-Correction Rate` (цель `0%`), `Abstention Precision`, `Style / Audience Score`, `Wall-clock Latency`, `Prefill + Output Tokens`.

**Критерий выхода `MA-0`:** зафиксирована базовая таблица метрик одноагентного режима (`Baseline`).

---

### Этап `MA-1`: Конвейер отчётов `brain-report` + `report-evidence/v1` (`EvidencePack`) — Приоритет №1

**Почему первый:** самая высокая отдача при минимальном риске. В [report_sources.py](../second_brain/reports/report_sources.py) уже есть `verify-citations`, `period-events`, серии, шаблоны и `report-save --draft`; в [review.md](../.agents/skills/brain-report/references/review.md) уже описан независимый ревьюер.

#### 1. Формат промежуточного результата: `report-evidence/v1` (`EvidencePack`)

```json
{
  "schemaVersion": "report-evidence/v1",
  "meta": {
    "templateId": "weekly-direction",
    "templateVersion": 1,
    "seriesId": "optional-series-id",
    "previousIssueId": "optional-prev-id",
    "audience": "management",
    "purpose": "deliverable",
    "period": {"start": "2026-11-09", "end": "2026-11-15", "dateField": "event"},
    "asOf": "2026-11-16"
  },
  "coverage": {
    "datedMatches": 12,
    "datedEntries": 15,
    "undatedEvents": 2,
    "incompleteSources": []
  },
  "glossaryOutputForms": [
    {"term": "WMS", "outputForm": "WMS, сценарии WMS"}
  ],
  "facts": [
    {
      "factId": "F01",
      "vaultFactId": "optional-shared-fact-uuid",
      "eventDate": "2026-11-12",
      "reportedDate": "2026-11-12",
      "dateBasis": "explicit",
      "entityIds": ["proj-example"],
      "category": "outcome",
      "claim": "Подтверждённое событие со ссылкой на первоисточник.",
      "owner": "Имя участника",
      "path": "Notes/Evidence/Example.md",
      "line": 65,
      "quote": "Точная дословная цитата из строки 65",
      "visibility": "shared"
    }
  ],
  "deltasVsPrev": [
    {"prevRef": "open_question_2", "status": "resolved", "byFactIds": ["F01"]}
  ],
  "gaps": [
    {"code": "undated_events", "detail": "2 события в области без подтверждённой даты не включены в период."}
  ]
}
```

#### 2. Изменения в ядре (`second_brain/reports/` + CLI)
- Новый модуль `second_brain/reports/evidence_pack.py` (переиспользует [report_sources.py](../second_brain/reports/report_sources.py) и [ops_visibility.py](../second_brain/vault/ops_visibility.py)):
  - **Команда CLI:** `second-brain --vault "$VAULT" --json report verify-evidence --stdin`
  - Проверяет схему `report-evidence/v1`, уникальность `factId`/`vaultFactId`, существование всех `path`, точность `line` + `quote` (включая `Archive/ProjectHistory/` и `Archive/DirectionHistory/`), приватный барьер (`deliverable_privacy_leak` при `purpose="deliverable"` на `People/`, `Settings/Owner.md`, `Settings/Workflows/`, `Settings/Glossary/` и `visibility != "shared"`), свежесть `templateVersion`/`templateRevision`.
  - Возвращает `{"status": "pass", "evidenceHash": "sha256:...", "verifiedFacts": N, "citations": [...], "warnings": [], "errors": []}` (готовый массив `citations[]` для `report-save`).
- Опциональный `--evidence-hash sha256:...` в `report-save` для сохранения метаданных верифицированного `EvidencePack` в состоянии выпуска.

#### 3. Изменения в навыках (`.agents/skills/brain-report/`)
- Обновить [brain-report/SKILL.md](../.agents/skills/brain-report/SKILL.md) и [review.md](../.agents/skills/brain-report/references/review.md), добавить компактный `references/pipeline.md`:
  - **Role R1 (Collector):** работает с CLI, собирает факты/дельты/пробелы, без связной прозы → возвращает только `EvidencePack`.
  - **Core Gate:** `report verify-evidence --stdin` (`0` токенов, `< 100 мс`).
  - **Role R2 (Writer — чистый контекст):** получает *только* верифицированный `EvidencePack` + `report-template-show` + `report-show PREV_ID`. Каждый тезис обязан опираться на `factId`; новые числа, даты, имена и причинно-следственные связи запрещены.
  - **Role R3 (Independent Critic — по умолчанию для всех выпусков отчётов, включая серийные):** в чистом контексте сверяет `draft ↔ EvidencePack ↔ template` (entailment check каждого утверждения, соблюдение тона/структуры шаблона, и при `purpose="deliverable"` — отсутствие утечек внутренних ID и личных наблюдений). Максимум 1 итерация правок R2.

#### 4. Приёмка и негативные тесты `MA-1`
- Автотесты (`tests/test_report_evidence_pack.py`): битая цитата (`invalid_quote`), утечка `People/`/`personal` в `deliverable` (`deliverable_privacy_leak`), дубль `vaultFactId`, битая схема, стабильность `evidenceHash`, совместимость с `report-save --draft` и `report-finalize`.
- Слепой A/B на наборе `MA-0`: `Unsupported Claim Rate → 0`, рост или паритет `Claim Recall` и `Style Score`.

---

### Этап `MA-2`: Разбор Входящих и ASR-транскриптов `brain-intake` + `intake-extract/v1` — Приоритет №2

#### Подфаза `MA-2a`: Детерминированный ASR Glossary Pre-Matcher в ядре (`0` токенов)
- **Модуль:** `second_brain/inbox/glossary_prematch.py` (через `personalization.api` к активному словарю `project → direction → vault`, `dataOnly: true`).
- **Команда CLI:** `second-brain --vault "$VAULT" --json inbox pre-match --file "Inbox/meeting.md" [--direction ID] [--project ID]` (и опциональный флаг `--with-glossary` в `inbox-prepare-chunk`).
- Детерминированно находит точные совпадения и совпадения по подтверждённым `aliases[]` **строго из `status == "active"`** (плюс канонические названия/алиасы проектов) и отдаёт `lineHints[{line, rawSpan, canonicalTerm, outputForm, glossaryId, matchKind}]` без изменения исходного файла.
- **Жёсткие запреты:** никогда не подставляет `proposed` термины; игнорирует короткие неоднозначные токены (`< 3` символов без границы слова); никогда не переписывает оригинал.

#### Подфаза `MA-2b`: Оконный конвейер `intake-extract/v1` (`IntakeIR`) для длинных транскриптов
- **Порог включения:** материал длиной `> 150` строк или `>= 3` окон `inbox-prepare-chunk`. Короткие заметки, письма и скриншоты разбираются 1 агентом (с подсказками `MA-2a`).
- **Формат `intake-extract/v1`:** `{schemaVersion, originalId, window, termResolutions[{line, rawSpan, canonicalTerm, glossaryId, status: "glossary_active"|"abstain", proposedQuestion?}], events[{localId, line, verbatimQuote, speaker, dateExpr, dateBasis, kind, normalizedSummary, candidateTargets[], uncertainty, needsOwnerQuestion}], peopleFacts[]}`.
- **Детерминированный барьер ядра (`inbox verify-extract --stdin`):** проверяет точное вхождение каждой `verbatimQuote` в указанную строку оригинала, подтверждает, что каждый `status == "glossary_active"` ссылается на действующую `active`-запись (`unverified_glossary_term` на `proposed`), и валидирует календарные выражения через [event_calendar.py](../second_brain/core/event_calendar.py).
- **Роли субагентов (`.agents/skills/brain-intake/references/transcript-pipeline.md`):**
  - **Role I1 (Window Extractors):** разбирают непересекающиеся окна `inbox-prepare-chunk` с `lineHints` из `MA-2a` и жёстким правилом **Abstention** (незнакомое ASR-слово → только `status: "abstain"`, без догадок по созвучию).
  - **Core Gate:** `inbox verify-extract --stdin` по каждому окну.
  - **Role I2 (Cross-Window Aggregator & Validator — чистый контекст):** получает только верифицированные `IntakeIR` всех окон, убирает дубли, учитывает отмену/пересмотр решений в хвосте встречи, проверяет отсутствие подмен `abstain`-терминов в сводках, отсекает однократный ASR-шум и передаёт итог на запись через `inbox-apply-chunk` (в изолированном `draft_tx` при пакетном разборе).
- **Приёмка и негативные тесты `MA-2`:** ловушки созвучия (`abstain`, `0%` over-correction), prompt injection внутри реплик транскрипта, пересмотр решения в конце встречи, неизменный SHA-256 оригинала.

---

### Этап `MA-3`: Параллельный недельный и квартальный синтез (`brain-weekly-review` + OKR)

- Переиспользует **`report-evidence/v1`** из `MA-1`.
- При `>= 3` направлениях в закрытом плане запускаются изолированные **Direction Collectors** (по 1 на направление), затем ядро выполняет **`report verify-evidence --merge`** (проверка всех цитат и дедупликация общих `vaultFactId` между направлениями), после чего **Executive Synthesizer** в чистом контексте собирает обзор и ставит в транзакционный черновик **`draft create --scenario weekly-review`** (`owner_review` в `#drafts`, `ops undo`).

---

### Этап `MA-4`: Формализация расследований (`brain-analyze`) и Adversarial Challenger гипотез

- Стыкуется с [brain-delegate](../.agents/skills/brain-delegate/SKILL.md) и [local-agent-research-spec.md](local-agent-research-spec.md).
- Формат IR **`analysis-evidence/v1`** жёстко разделяет `observations[]` (метрики/логи/SHA из Gateway R3.4), `hypotheses[]` (механизм, подтверждения, опровержения, `missingEvidence[]`, `discriminatingTest`) и `verdict` (`confirmed` | `probable_with_gaps` | `inconclusive`; ядро запрещает `confirmed` при непустом `missingEvidence`).
- **Adversarial Hypothesis Challenger** в чистом контексте получает только `analysis-evidence/v1` и пытается опровергнуть ведущий диагноз (проверяя альтернативы вроде кэша vs утечки, всплеска нагрузки vs деградации кода, неполной телеметрии).
- Проверка на семействах `M1–M6` и `O1–O6` из [local-agent-research-spec.md](local-agent-research-spec.md) — целевой показатель уверенных ложных диагнозов `0%`.

---

### Этап `MA-5`: Локальные модели (M5 Pro 48 ГБ), наблюдаемость и задел под Этап 5

1. **Профиль локального исполнения ([local-agents-harness-guide.md](local-agents-harness-guide.md)):** режим `sequential-clean-context` (`concurrency: 1`) для локальных моделей на 48 ГБ с жёсткими бюджетами IR (`<= 32 KiB` для `EvidencePack`, `<= 24 KiB` на окно `IntakeIR`).
2. **Наблюдаемость в веб-панели (`#ops` и `#drafts`):** компактная строка-паспорт IR по аналогии с `GateReport` (`IR: report-evidence/v1 · 18 цитат проверено · 2 пробела · Critic: PASS`).
3. **Совместимость с опциональным Этапом 5:** все IR (`GateReport`, `report-evidence/v1`, `intake-extract/v1`, `analysis-evidence/v1`) детерминированно хэшируются и самодостаточны для будущего опционального встроенного evaluator.

---

## 4. Границы и анти-паттерны (чего сознательно НЕ делаем)

1. Не переводим на multi-agent рутинные команды (`brain-ask`, `brain-overview`, `brain-plan`, `brain-record`, `brain-person`, `glossary-triage`, короткие входящие `<= 150` строк).
2. Не делаем агента, переписывающего исходный текст транскрипта (`Sources/Originals/` неприкосновенен).
3. Не делаем многораундовых дебатов агентов (`> 1–2` итераций) из-за риска *herding* и кратного расхода токенов.
4. Не передаём между агентами свободную прозу без координат и проверки ядром.
5. Сохраняем zero-dependency ядро (`dependencies = []`, `0` прямых вызовов LLM API из `second_brain/`).

---

## 5. Порядок внедрения и критерии перехода

```mermaid
flowchart LR
    MA0["MA-0: Общий IR-конверт + Baseline A/B"] --> MA1["MA-1: brain-report + report-evidence/v1 + Critic (Приоритет 1)"]
    MA0 --> MA2a["MA-2a: Core glossary pre-match (0 токенов)"]
    MA1 --> MA3["MA-3: brain-weekly-review fan-out"]
    MA2a --> MA2b["MA-2b: brain-intake оконный IntakeIR + abstain"]
    MA1 --> MA4["MA-4: brain-analyze + analysis-evidence/v1 + Challenger"]
    MA2b --> MA5["MA-5: Локальный профиль M5 Pro + паспорта в UI"]
    MA3 --> MA5
    MA4 --> MA5
```

| Этап | Главная ценность | Изменения в ядре Python | Изменения в навыках / UI | Критерий перехода |
|---|---|---|---|---|
| **`MA-0`** | Базовая линейка качества и единый стандарт IR | `core/ir_common.py` (~150–250 строк) | Методика Blind A/B | Зафиксирован Baseline на синтетике и копии пилота |
| **`MA-1`** | Отчёты без выдуманных фактов и с чистым стилем (Critic по умолчанию для всех выпусков) | `reports/evidence_pack.py` + `report verify-evidence` | `brain-report` (`SKILL.md`, `review.md`, `pipeline.md`) | `Unsupported Claim Rate → 0`, Blind A/B `Net Lift > 0`, тесты зелёные |
| **`MA-2a`** | Мгновенная подсказка активного словаря при любом разборе | `inbox/glossary_prematch.py` + `inbox pre-match` | `brain-intake/SKILL.md` | `0` ложных срабатываний на `proposed`, `0` правок оригинала |
| **`MA-2b`** | Разбор часовых созвонов без потерь хвоста и ASR-фантазий | `inbox/extract_verify.py` + `inbox verify-extract` | `brain-intake/references/transcript-pipeline.md` | `ASR Over-Correction == 0%`, отмены в хвосте пойманы, injection заблокирован |
| **`MA-3`** | Полный недельный/квартальный обзор по 3+ направлениям | `--merge` в `report verify-evidence` | `brain-weekly-review/SKILL.md` | `0` дублей `factId`, валидный `owner_review` черновик |
| **`MA-4`** | Расследования инцидентов без ложных диагнозов | `vault/analysis_evidence.py` + `analyze verify-evidence` | `brain-analyze` + `brain-delegate` | `0%` ложных `confirmed` диагнозов на `M1–M6` / `O1–O6` |
| **`MA-5`** | Предсказуемая работа на M5 Pro 48 ГБ и прозрачность в UI | Бюджеты IR + метаданные в `draft_tx` / `#ops` | Компактные бейджи IR в `#drafts`/`#ops` + harness-гайд | Проверен `concurrency: 1` и E2E веб-панели |
