---
type: doc
schema_version: 1
updated: 2027-01-02
status: proposed
---

# Роадмап: Единые многоагентные конвейеры и формализованные IR в Second Brain (`MA-0`–`MA-5`)

> **Ключевой принцип:** вместо отдельных разрозненных конвейеров под каждую сущность во всём Second Brain строятся ровно **два универсальных многоагентных потока** поверх **zero-dependency Python-ядра** (`dependencies = []`, `0` LLM-вызовов в ядре):
> 1. **Поток 1 — Единый конвейер синтеза и сжатия (`Evidence Synthesis Pipeline`):** один предметно-нейтральный IR `evidence-pack/v1` + одна детерминированная проверка ядра `evidence verify` + 3 сменных профиля (`report`, `brief`, `analysis`). Одинаково работает во всех направлениях хранилища (ИТ-менеджмент, парфюмерия, личная жизнь, исследования): покрывает `## Коротко` любых карточек (`Directions`, `Projects`, `Plans`, `Objectives`, `KRs`, `Gantt Groups`, `Initiatives`, `Tasks`, `Notes`, `shared Person`), фрагменты Ганта (`gantt-report --fragments`), все отчёты, обзоры и разборы.
> 2. **Поток 2 — Входящий конвейер извлечения (`Inbound Extraction Pipeline`):** IR `intake-extract/v1` + детерминированные `inbox pre-match` и `inbox verify-extract` для длинных и шумных ASR-транскриптов / голосовых заметок без изменения оригиналов.
>
> *(Уже работающие специализированные контуры — гейт ситуативных навыков [skill-gate.md](../.agents/skills/brain-personalize/references/skill-gate.md) и разработка кода [brain-dev](../.agents/skills/brain-dev/SKILL.md) — сохраняются без изменений и органично дополняют эту систему.)*

## Согласованные решения владельца (02.01.2027)

1. **Порядок старта (согласовано):** начинаем с **`MA-0` + `MA-1`** (общий движок `evidence-pack/v1` + профиль `report` + слепой A/B-замер на копии пилота) и параллельно **`MA-2a`** (детерминированный `inbox pre-match` по активному словарю в ядре, `0` токенов).
2. **Независимый Critic (согласовано):** включён **по умолчанию для всех выпусков отчётов, включая серийные** (и для всех запусков конвейера по профилям `brief` и `analysis`).
3. **Пороги каскадирования (согласовано):** на этапах `MA-0..MA-2` держим откалиброванные дефолты в профилях навыков (`cloud` / `local`) + одноразовое переопределение фразой в чате, не перегружая веб-панель числовыми крутилками; при подтверждённой потребности в `MA-5` добавляется один 3-позиционный режим (`авто` / `всегда конвейер` / `всегда 1 агент`).
4. **Автоматическое применение без дополнительного подтверждения в UI (согласовано):** в интерактивных запросах владельца конвейеры `MA-1..MA-4` **не требуют ручного апрува в `#drafts`**. После прохождения детерминированного барьера ядра (`Core Gate PASS`) и независимого `Critic PASS` изменения (обновление `## Коротко` карточек проектов/Ганта, фрагменты `gantt-report`, выпуски отчётов, `inbox-apply`) **применяются автоматически** штатными командами записи с:
   - **атомарным `opId` и откатом `ops undo`** (в `#ops` сохраняется паспорт `evidenceHash` + `Critic: PASS` для прозрачного аудита и отката в 1 клик);
   - **неприкосновенностью ручных правок (`manual=true`)** — автоматика никогда не перезатирает вручную написанную владельцем формулировку/срок (фиксирует событие в истории и сообщает в ответе, что карточка защищена `manual=true`);
   - **жёстким стопом на провале гейта** — если `Core Gate` или `Critic` выявили битую цитату, домысел, утечку приватности или конфликт ревизий (после лимита автодоработки), запись не выполняется с браком, а агент честно показывает причину остановки.
   *(Для фоновых запусков по расписанию `schedule-run` сохраняется существующая политика безопасности; ручное подтверждение остаётся только там, где оно уже закреплено инвариантами продукта — например, `glossary-triage`, `skill-migration` и эскалация `vault`/`deliverable` навыков.)*
5. **Полная доменная нейтральность (согласовано, по `AGENTS.md`):** ядро и схемы IR не завязаны на ИТ или корпоративный менеджмент. Поля планирования/Ганта (`planning`) и технические атрибуты источников (`sourceKey`, `utcWindow`, `codeSha`) — строго опциональные блоки. Предметные правила (например, дозировка, мацерация и IFRA в «Парфюмерии» или референсы анализов в «Личном») приходят из **активного словаря** и **ситуативных навыков (`skill-spec/v2`)** выбранного направления, которые передаются в `Synthesizer` и `Critic`. Все этапы `MA-0..MA-4` принимаются на **трёх сосуществующих синтетических направлениях** (ИТ, Личное, Парфюмерия).

---

## 1. Архитектурные инварианты

1. **Request Cascading (1 агент по умолчанию):** на простых, коротких и точечных задачах (1 карточка, 1 дата, 1 факт, короткое входящее `<= 150` строк) всегда работает **1 агент (`A0/A1`)** без спавна субагентов. Конвейер включается только при реальной нагрузке на контекст, жёстком сжатии большого числа фактов или выпуске отчёта.
2. **Единый 4-принципный стандарт IR** для обоих потоков:
   - **Компактный типизированный JSON** вместо пересказа свободным текстом (экономия prefill в 5–10× и отсутствие потерь на handoff).
   - **Якорение на неизменяемый первоисточник:** каждый факт несёт `{path, line, verbatimQuote}` (или `factId`), проверяемый ядром *до* следующего агента.
   - **Явное воздержание (`abstain` / `gaps[]`):** легальные поля неопределённости, чтобы модель не додумывала ASR-созвучия и не прятала пробелы за красивой прозой.
   - **Приватный барьер на уровне схемы:** `visibility`, `purpose`, `audience` и жёсткий отказ (`deliverable_privacy_leak`) на `People/`, `Settings/Owner.md`, `Settings/Workflows/`, `Settings/Glossary/` и `personal=true` при `purpose="deliverable"`.
3. **Неприкосновенность оригиналов (`Sources/Originals/`):** транскрипты, голосовые расшифровки и цитаты никогда не переписываются корректорами; нормализация существует строго как аннотационный слой поверх исходных строк.
4. **Стыковка с персонализацией направления (`skill-spec/v2` + Словарь v2):** `Synthesizer` и `Critic` получают активный `outputForm` словаря и выбранные через `candidates → resolve` ситуативные навыки целевого направления (`<= 2–3` компактных правила). Так один универсальный движок соблюдает специфику любого домена без хардкода в ядре.
5. **Совместимость с локальными моделями (Apple M5 Pro 48 ГБ):** оба потока поддерживают режим `concurrency: 1` (последовательное выполнение ролей в чистых коротких окнах контекста, [local-agent-research-spec.md](local-agent-research-spec.md), [local-agents-harness-guide.md](local-agents-harness-guide.md)).

```mermaid
flowchart LR
    Req["Интерактивный запрос владельца"] --> Router{"Порог каскадирования"}
    Router -->|"Точечный / короткий"| Single["1 агент (A0/A1) + CLI"]
    Router -->|"Синтез / сжатие / отчёт / разбор"| P1["Поток 1: Evidence Synthesis Pipeline"]
    Router -->|"Длинный ASR-транскрипт > 150 строк"| P2["Поток 2: Inbound Extraction Pipeline"]

    P1 --> C1["Collector(s) → evidence-pack/v1"]
    C1 --> G1["Core Gate: evidence verify (0 токенов, цитаты, factId, manual=true, приватность, hash)"]
    G1 -->|"PASS"| S1["Synthesizer (чистый контекст, профиль: report | brief | analysis)"]
    S1 --> F1["Core Format Gate (лимиты 160/200/240/700/105, citations, gaps)"]
    F1 --> CR1["Isolated Critic / Challenger (чистый контекст: IR ↔ черновик)"]
    CR1 -->|"PASS"| A1["Автоматическая запись (opId + ops undo + паспорт в #ops)"]

    P2 --> PM["Core: inbox pre-match (активный словарь, 0 токенов)"]
    PM --> W2["Window Extractors → intake-extract/v1 (с abstain)"]
    W2 --> G2["Core Gate: inbox verify-extract (verbatimQuote, даты, запрет proposed)"]
    G2 -->|"PASS"| AG["Cross-Window Aggregator & Validator"]
    AG --> A2["Автоматический inbox-apply-chunk (opId + ops undo)"]
    A2 -.->|"Обновление ## Коротко затронутых карточек"| P1
```

---

## 2. Полная матрица покрытия продукта

| Контур продукта | Поток и профиль | Порог включения конвейера | IR и барьер ядра | Режим записи |
|---|---|---|---|---|
| **Отчёты и серии** (`brain-report`) | **Поток 1 · `report`** (`MA-1`) | Все выпуски отчётов (включая серийные; Critic включён по умолчанию) | `evidence-pack/v1` + `evidence verify` | Автоматически (`report-save`, `opId`, `ops undo`) |
| **Недельные и квартальные обзоры** (`brain-weekly-review`) | **Поток 1 · `report`** (`MA-1`, `--merge`) | Любой обзор закрытого плана (`>= 3` направлений — fan-out по направлениям) | `evidence-pack/v1` + `evidence verify --merge` | Автоматически в чате (`weekly-review --save`, `ops undo`); `schedule-run` оставляет `owner_review` |
| **Сводки карточек, PM, Гант и исследовательские проекты** (`Directions`, `Projects`, `Plans`, `Objectives`, `KRs`, `Groups`, `Initiatives`, `Tasks`, `Notes`, `gantt-report --fragments`, `reconcile briefs`) | **Поток 1 · `brief`** (`MA-3`) | Жёсткое сжатие (`gantt-report --fragments`; карточка с `>= 5` событиями/наблюдениями или `>= 2` дочерними сущностями; массовое обновление `>= 3` карточек) | `evidence-pack/v1` + `evidence verify` + форматные лимиты (для плановых карточек — `gantt_brief_format.py` / `report_fragments.py`; для внеплановых — сводка + правила `skill-spec/v2`) | Автоматически (`project-update` / `gantt-edit` / `gantt-report --fragments`, единый `opId`, `ops undo`, защита `manual=true`) |
| **Расследования, сравнения и разбор причин** (`brain-analyze` + `brain-delegate`) | **Поток 1 · `analysis`** (`MA-4`) | Любой разбор причин/аномалий и сравнение вариантов с конкурирующими гипотезами (ИТ-инцидент, брак/помутнение парфюмерной партии, расхождение сметы) | `evidence-pack/v1` (`observations` + `hypotheses[]`, `codeSha`/`utcWindow` опциональны) + `evidence verify` + R3.4 при наличии Gateway | Вывод в чат; сохранение `analysis/v1` по запросу (`ops undo`) |
| **Длинные ASR-транскрипты, лекции и голосовые заметки** (`brain-intake`) | **Поток 2 · Inbound** (`MA-2`) | `MA-2a` (`inbox pre-match`) — **для всех** материалов по словарю направления; `MA-2b` (оконный конвейер) — при `> 150` строк или `>= 3` окон | `intake-extract/v1` + `inbox pre-match` + `inbox verify-extract` | Автоматический `inbox-apply-chunk` (`ops undo`); `abstain`-термины (например, незнакомые молекулы или сервисы) → в вопросы/бэклог без угадывания |
| **Ситуативные навыки** (`brain-personalize`) | **Уже реализовано (Этап 4)** | Новые/редактируемые/мигрируемые навыки | `skill-spec/v2` + `evalSpec` + `GateReport` | `context apply` (`allowInteractiveSkills`) / UI для `vault`/`deliverable` |
| **Разработка кода** (`brain-dev`) и **Gateway** (`brain-gateway`) | **Уже реализовано** | Внешний Git-репо / внешние MCP | Allowlist `Handoff`, R3.4 | `git worktree` + Challenger; vault-запись по подтверждению |
| **Точечные операции** (`brain-ask`, `brain-overview`, `brain-person`, точечные `task-due`/`task-forecast`/`plan-add`, 1 простое `## Коротко`, короткий `brain-intake <= 150` строк, `glossary-triage`) | **НЕ переводим на multi-agent** | Всегда **1 агент (`A0/A1`)** | Штатные ревизии, `verify-citations`, `check` | Штатно, максимальная скорость |

---

## 3. Единые IR-контракты и детерминированные команды ядра

### 3.1. `evidence-pack/v1` (Поток 1 — доменно-нейтральный IR для `report`, `brief`, `analysis`)

```json
{
  "schemaVersion": "evidence-pack/v1",
  "profile": "brief",
  "meta": {
    "audience": "owner",
    "purpose": "owner",
    "directionId": "dir-example",
    "period": {"start": "2026-11-01", "end": "2026-11-30", "dateField": "event"},
    "asOf": "2026-12-01",
    "templateId": null,
    "templateVersion": null,
    "seriesId": null,
    "previousIssueId": null,
    "resolvedSkillIds": []
  },
  "targets": [
    {
      "targetId": "proj-cedar-trials",
      "kind": "project",
      "level": 1,
      "parentId": "dir-perfumery",
      "manualProtected": false,
      "attributes": {"domain": "perfumery", "stage": "maceration"},
      "planning": null
    }
  ],
  "coverage": {
    "datedMatches": 14,
    "datedEntries": 18,
    "undatedEvents": 1,
    "incompleteSources": []
  },
  "glossaryOutputForms": [
    {"term": "Iso E Super", "outputForm": "Iso E Super"}
  ],
  "facts": [
    {
      "factId": "F01",
      "vaultFactId": "optional-shared-fact-uuid",
      "level": "project",
      "targetIds": ["proj-cedar-trials"],
      "eventDate": "2026-11-12",
      "reportedDate": "2026-11-12",
      "dateBasis": "explicit",
      "category": "measurement",
      "claim": "Проба №8 с 1.2% Iso E Super после 6 недель мацерации держится на блоттере 8 ч, на коже — 2 ч.",
      "measurement": {"metric": "стойкость на коже", "value": 2, "unit": "ч", "condition": "6 нед. мацерации, 1.2% Iso E Super"},
      "owner": null,
      "path": "Notes/Кедровые пробы — журнал.md",
      "line": 42,
      "quote": "Проба №8 (1.2% Iso E Super, 6 недель): блоттер 8 ч, кожа 2 ч",
      "visibility": "shared",
      "sourceMeta": null,
      "escalationCandidate": null
    }
  ],
  "deltasVsPrev": [],
  "hypotheses": [],
  "gaps": [
    {"code": "missing_measurement", "detail": "Нет повторного замера пробы №8 при влажности > 50%."}
  ]
}
```

- **Универсальные категории `facts[].category`:** `"observation"` | `"measurement"` | `"outcome"` | `"decision"` | `"blocker"` | `"risk"`.
- **Опциональные блоки (заполняются только когда применимы к карточке/источнику):**
  - `targets[].planning`: `{planId, due, forecast, completed, readinessPct, criteriaSummary}` — для задач, КР, целей и планов в Ганте (`null` для внеплановых проектов, парфюмерных проб и личных заметок).
  - `facts[].measurement`: `{metric, value, unit, condition}` — одинаково работает для `p95 = 120 ms` в ИТ, `стойкость = 2 ч` / `ввод = 1.2%` в парфюмерии, `смета = 450 000 ₽` или `гемоглобин = 142 г/л` в личном.
  - `facts[].sourceMeta`: `{sourceKey, utcWindow, codeSha}` — опциональные координаты технического источника (Gateway / Git).
  - `facts[].escalationCandidate`: `{resultId, confirmed, unresolved, external, impactedDue}` — только для `gantt-report --fragments`.

**Единая команда ядра:** `second-brain --vault "$VAULT" --json evidence verify [--merge] --stdin`
- Живёт в одном модуле `second_brain/core/evidence_pack.py` + обвязка чтения хранилища в `second_brain/vault/evidence_verify.py` (переиспользует [report_sources.py](../second_brain/reports/report_sources.py), [ops_visibility.py](../second_brain/vault/ops_visibility.py), [gantt_brief_format.py](../second_brain/planning/gantt_brief_format.py) и [report_fragments.py](../second_brain/planning/report_fragments.py) — **0 дублирования**).
- Проверяет детерминированно (`0` токенов, `< 100 мс`):
  1. Схему `evidence-pack/v1` и допустимые профильные секции (`report` / `brief` / `analysis`).
  2. 100% существование `path`, корректность `line` и точное вхождение `quote` (включая `Archive/ProjectHistory/` и `Archive/DirectionHistory/`).
  3. Дедупликацию `vaultFactId` между проектами, направлениями и планами (при `--merge` объединяет несколько `evidence-pack/v1` без двойного подсчёта).
  4. Приватный барьер: при `purpose == "deliverable"` жёсткий отказ (`deliverable_privacy_leak`) на любые пути из `People/`, `Settings/Owner.md`, `Settings/Workflows/`, `Settings/Glossary/` и `visibility != "shared"`.
  5. Живую сверку флага `manualProtected` (для профиля `brief` возвращает актуальный статус `manual=true` на каждой целевой карточке, чтобы Synthesizer и Commit её не перезаписали).
  6. Возвращает `{"status": "pass", "evidenceHash": "sha256:...", "verifiedFacts": N, "citations": [...], "protectedTargetIds": [...], "warnings": [], "errors": []}`.

### 3.2. `intake-extract/v1` (Поток 2 — длинные ASR-транскрипты)

```json
{
  "schemaVersion": "intake-extract/v1",
  "originalId": "orig-uuid",
  "window": {"startLine": 1, "endLine": 180},
  "termResolutions": [
    {"line": 42, "rawSpan": "собордерс", "canonicalTerm": "/api/app/sub-orders/v2/detail", "glossaryId": "b97949ec-...", "status": "glossary_active"},
    {"line": 65, "rawSpan": "БМС-ку", "canonicalTerm": null, "glossaryId": null, "status": "abstain", "proposedQuestion": "Что имелось в виду под «БМС-ку» в контексте покрытия профиля нагрузки?"}
  ],
  "events": [
    {
      "localId": "W1-E1",
      "line": 83,
      "verbatimQuote": "решили перенести проверку на четверг",
      "speaker": "Антон Ващенко",
      "dateExpr": "на четверг",
      "dateBasis": "relative_to_meeting",
      "kind": "decision",
      "normalizedSummary": "Проверку /api/app/sub-orders/v2/detail перенесли на четверг.",
      "candidateTargets": [{"kind": "project", "id": "proj-stress-prod"}],
      "uncertainty": null,
      "needsOwnerQuestion": false
    }
  ],
  "peopleFacts": []
}
```

**Две детерминированные команды ядра (`second_brain/inbox/`):**
- `inbox pre-match --file "Inbox/meeting.md" [--direction ID] [--project ID]` — прогон по `status == "active"` словарю и проектам (`0` токенов, никогда не подставляет `proposed`, не меняет файл).
- `inbox verify-extract --stdin` — проверяет дословное совпадение `verbatimQuote` со строкой оригинала, валидность всех `glossary_active` ID (`unverified_glossary_term` при попытке подсунуть `proposed`) и календарные выражения через [event_calendar.py](../second_brain/core/event_calendar.py).

---

## 4. Подробный поэтапный план (`MA-0` → `MA-5`)

### Этап `MA-0`: Единый движок `evidence-pack/v1` + `evidence verify` + Baseline Blind A/B

**Цель:** построить один раз общий фундамент Потока 1 (для `report`, `brief` и `analysis`) и зафиксировать честную базовую линейку качества 1 агента.

**Состав работ:**
1. **Ядро:** `second_brain/core/evidence_pack.py` (схема, нормализация, хэш `evidenceHash`, коды отказов) + `second_brain/vault/evidence_verify.py` + CLI `evidence verify [--merge] --stdin`.
2. **Бенчмарк-стенд (3 сосуществующих синтетических направления из `examples/` — ИТ-проекты, Личная жизнь, Парфюмерия + временная read-only копия пилота):**
   - 3 кейса профиля `report` (еженедельная сводка ИТ-направления, сравнение парфюмерных проб `test-results`, внешняя выписка/отчёт `deliverable` с проверкой приватности личных наблюдений),
   - 3 кейса профиля `brief` (массовая актуализация `## Коротко` по дереву Ганта/OKR + `gantt-report --fragments`, сжатие журнала 15 парфюмерных проб с условиями мацерации/кожи/блоттера, сводка личного проекта «Ремонт»),
   - 2–3 длинных транскрипта / голосовых расшифровок (300–800 строк) с ASR-ловушками созвучия (как ИТ-термины, так и парфюмерные вещества вроде `Iso E Super` / `Ambroxan` / `Hedione`) и пересмотром решений в хвосте.
3. **Метрики Blind A/B:** `Claim Recall`, `Unsupported Claim Rate`, `Compression Fidelity` (`Level Inflation`, `Caveat Drop`, `Escalation Drift`), `Named Entity Accuracy (NEA)`, `ASR Over-Correction Rate` (цель `0%`), `Style Score`, `Wall-clock Latency`, `Prefill/Output Tokens`.

**Критерий выхода:** `evidence verify` покрыт автотестами (`0` дублирования логики цитат), зафиксирована таблица Baseline 1 агента.

---

### Этап `MA-1`: Профиль `report` (`brain-report` + `brain-weekly-review`) — Приоритет №1

**Состав работ:**
1. **Навыки:** обновить [brain-report/SKILL.md](../.agents/skills/brain-report/SKILL.md), [review.md](../.agents/skills/brain-report/references/review.md), [brain-weekly-review/SKILL.md](../.agents/skills/brain-weekly-review/SKILL.md), добавить компактный общий протокол `references/synthesis-pipeline.md`:
   - **Role R1 (Collector(s)):** собирает факты в `evidence-pack/v1` (для `weekly-review` с `>= 3` направлениями — fan-out по направлениям с `evidence verify --merge`).
   - **Core Gate:** `evidence verify --stdin` → возвращает `evidenceHash` и готовый `citations[]`.
   - **Role R2 (Writer — чистый контекст):** пишет строго из проверенного `evidence-pack/v1` + `report-template` + прошлый выпуск серии.
   - **Role R3 (Independent Critic — по умолчанию для всех выпусков, включая серийные):** проверяет entailment каждого тезиса, соответствие шаблону/тону, дельты к прошлому выпуску и (при `deliverable`) приватный барьер. Максимум 1 итерация автодоработки R2.
   - **Автоматическая запись:** при `Critic PASS` выпуск сразу сохраняется через `report-save` / `weekly-review --save` (без дополнительного подтверждения в UI) с `evidenceHash`, `opId` и `ops undo`.
2. **Ядро:** опциональный `--evidence-hash sha256:...` в `report-save` и сохранение краткого паспорта (`evidenceHash`, `verifiedFacts`, `criticVerdict`) в метаданных операции `#ops`.
3. **Приёмка и негативные тесты:** битая цитата (`invalid_quote`), утечка `People/`/`personal` в `deliverable` (`deliverable_privacy_leak`), дубль `vaultFactId`, домысел Writer'а вне `factId` пойман Critic'ом, автоматический save + `ops undo`, Blind A/B `Net Lift > 0` против Baseline `MA-0`.

---

### Этап `MA-2`: Входящий конвейер `brain-intake` (`MA-2a` параллельно с `MA-1` → `MA-2b`) — Приоритет №2

- **Подфаза `MA-2a` (делаем параллельно с `MA-1`):**
  - `second_brain/inbox/glossary_prematch.py` + CLI `inbox pre-match` + флаг `--with-glossary` в `inbox-prepare-chunk`.
  - Детерминированные `lineHints` по **активному** словарю и проектам (`0` токенов, `0` правок оригинала, запрет `proposed`).
  - Сразу усиливает даже одноагентный разбор любого материала.
- **Подфаза `MA-2b` (оконный конвейер для длинных транскриптов `> 150` строк / `>= 3` окон):**
  - `second_brain/inbox/extract_verify.py` + CLI `inbox verify-extract --stdin`.
  - **Role I1 (Window Extractors):** разбирают непересекающиеся окна в `intake-extract/v1` с жёстким правилом **Abstention** (незнакомое ASR-слово → только `status: "abstain"`, без догадок по созвучию).
  - **Core Gate:** `inbox verify-extract --stdin` по каждому окну.
  - **Role I2 (Cross-Window Aggregator & Validator — чистый контекст):** склеивает `intake-extract/v1` всех окон, убирает дубли, отрабатывает отмену раннего решения в хвосте встречи, проверяет отсутствие подмен `abstain`-терминов в сводках.
  - **Автоматическая запись:** оркестратор сразу применяет верифицированный пакет через `inbox-apply-chunk` (без ручного подтверждения в UI, с `opId` и `ops undo`); нераспознанные `abstain`-термины уходят в `glossary propose` (backlog) / вопросы `triage`. При затрагивании `>= 3` карточек проектов/КР обновление их `## Коротко` передаётся в Поток 1 (профиль `brief`, `MA-3`).
- **Негативные тесты `MA-2`:** ASR-ловушки созвучия (`0%` over-correction), prompt injection в тексте реплики, пересмотр решения в хвосте встречи, неизменный SHA-256 оригинала.

---

### Этап `MA-3`: Профиль `brief` — Универсальное сжатие и приёмка саммари любых карточек (PM, Гант, Парфюмерия, Личное)

**Цель:** закрыть главную точку жёсткой компрессии (десятки фактов/наблюдений → `160`/`200`/`700` знаков) сразу для **всех** сущностей и направлений хранилища: `Directions`, `Projects`, `Plans`, `Objectives`, `KRs`, `Gantt Groups`, `Initiatives`, `Tasks`, `Notes`, `gantt-report --fragments` и массового `reconcile briefs` ([brain-vault](../.agents/skills/brain-vault/SKILL.md)).

**Как работает конвейер (на базе уже готового `evidence-pack/v1` и `evidence verify` из `MA-0`):**
1. **Bottom-Up Collector:** собирает факты, измерения и наблюдения по карточке или иерархии (`Задачи/Пробы → Проекты/Инициативы → КР/Цели → Направление`) в `evidence-pack/v1` (`profile: "brief"`), заполняя `planning` только для плановых/Гант-сущностей, `measurement` — для количественных наблюдений, и фиксируя `manualProtected` + активные `skill-spec/v2` выбранного направления.
2. **Core Gate:** `evidence verify --stdin` проверяет цитаты, `factId`, защиту `manual=true`.
3. **Compressor / Writer (чистый контекст):** сжимает проверенный `evidence-pack/v1` с учётом активных ситуативных навыков направления:
   - для карточек в плане/Ганте и `gantt-report --fragments` — строгий формат [gantt.md](../.agents/skills/brain-plan/references/gantt.md#formatting-briefs-and-events) (`<= 160` вводная, `Сделано → Дальше → Мешает → Риск → Срок → Решение`, `<= 700` всего; `summary <= 200`, `escalation <= 105`);
   - для внеплановых, исследовательских и личных карточек (например, парфюмерные пробы, каталог, ремонт) — точная сжатая сводка только по подтверждённым наблюдениям/измерениям и доменным правилам `skill-spec/v2`, **без искусственного натягивания пустых менеджерских полей (`Риск`/`Срок`/`Эскалация`)**.
4. **Core Format Gate (`0` токенов):** детерминированная проверка лимитов и структуры через существующие [gantt_brief_format.py](../second_brain/planning/gantt_brief_format.py) и [report_fragments.py](../second_brain/planning/report_fragments.py) (для плановых карточек и фрагментов).
5. **Compression Faithfulness Critic (изолированная приёмка сжатия, чистый контекст):** получает пару `(evidence-pack/v1 + активные skill-spec/v2 ↔ сжатые саммари)` и проверяет 4 специфичных дефекта жёсткой компрессии:
   - **No Level Inflation:** готовность одной задачи (`100%`) не выдаётся за достижение КР, а удачный тест одного аккорда — за готовую формулу всей коллекции;
   - **No Caveat Drop:** при урезании до `160`/`200` знаков не пропадают критичные условия и оговорки (`forecast ≠ due`, «на блоттере 8 ч vs на коже 2 ч», срок мацерации, неполные замеры, свежее решение не затирается старым фактом);
   - **No Escalation Drift** (для плановых фрагментов): в `escalation` попадает *только* подтверждённый неразрешённый внешний блокер с влиянием на конкретный активный срок;
   - **No Signal Loss:** главный блокер, ограничение (например, порог IFRA или перенос срока) или решающее измерение не выпадают ради второстепенных деталей.
6. **Автоматическое применение без UI-подтверждения:** при `Critic PASS` оркестратор сразу записывает обновлённые `## Коротко` / фрагменты через `project-update` / `gantt-edit` / `gantt-report --fragments` (оставляя `manual=true` карточки нетронутыми и сообщая о них в ответе) под групповым `opId` с полным откатом `ops undo` и паспортом `evidenceHash` в `#ops`.

**Приёмка и негативные тесты `MA-3`:** прогоны на **всех 3 синтетических направлениях** (ИТ-план/Гант, Парфюмерия, Личное) + копии пилота: проверка всех 4 дефектов сжатия, отсутствие навязанных менеджерских полей в парфюмерных/личных заметках, защита `manual=true` (`0` перезаписей), соблюдение лимитов `160`/`200`/`240`/`700`/`105`, автоматическое применение + полный откат `ops undo`, Blind A/B `Net Lift > 0`.

---

### Этап `MA-4`: Профиль `analysis` (`brain-analyze` + `brain-delegate` + Adversarial Challenger)

- Использует тот же доменно-нейтральный `evidence-pack/v1` (`profile: "analysis"`, с секцией `hypotheses[]` — конкурирующие объяснения, `supportingObsIds`, `contradictingObsIds`, `missingEvidence[]`, `discriminatingTest`) и `evidence verify` (запрещает `verdict: "confirmed"` при непустом `missingEvidence`; для технических источников дополнительно проверяет `source-context`, `utcWindow`, `codeSha` и границы R3.4 Gateway).
- **Adversarial Hypothesis Challenger (чистый контекст):** получает только `evidence-pack/v1` (+ активные `skill-spec/v2` направления) и пытается опровергнуть ведущий диагноз — одинаково работает и для ИТ-инцидентов ([local-agent-research-spec.md](local-agent-research-spec.md) `M1–M6` / `O1–O6`: кэш vs утечка, очередь vs деградация), и для нетехнических разборов (например, причина помутнения парфюмерной партии или роста личной сметы на 30%).
- При запросе «сохрани разбор» — автоматическая запись `analysis/v1` с `evidenceHash` и `ops undo` без дополнительного подтверждения в UI.

---

### Этап `MA-5`: Локальный профиль (M5 Pro 48 ГБ), наблюдаемость в `#ops` и задел под Этап 5

1. **Профиль локального исполнения ([local-agents-harness-guide.md](local-agents-harness-guide.md)):** режим `sequential-clean-context` (`concurrency: 1` на 48 ГБ) с жёсткими бюджетами IR (`<= 32 KiB` для `evidence-pack/v1`, `<= 24 KiB` на окно `intake-extract/v1`).
2. **Прозрачность автоприменения в `#ops`:** компактный паспорт на записях автоматического конвейера по аналогии с бейджем `из чата · проверено гейтом` из Этапа 4: `авто · evidence-pack/v1 (brief/report/analysis) · 24 цитаты · Critic: PASS` + кнопка «Откатить» в 1 клик.
3. **Опциональный 3-позиционный режим в настройках (`авто` / `всегда конвейер` / `всегда 1 агент`):** добавляется только если по итогам эксплуатации `MA-1..MA-4` появится реальная потребность.
4. **Совместимость с опциональным Этапом 5:** все 3 IR (`GateReport`, `evidence-pack/v1`, `intake-extract/v1`) детерминированно хэшируются и готовы к будущему опциональному встроенному evaluator без переделки контрактов.

---

## 5. Границы и анти-паттерны (чего сознательно НЕ делаем)

1. Не переводим на multi-agent точечные операции (`brain-ask`, `brain-overview`, `brain-person`, точечные `task-due`/`task-forecast`/`plan-add`, 1 простое `## Коротко`, короткий `brain-intake <= 150` строк, `glossary-triage`).
2. Не делаем агента, переписывающего исходный текст транскрипта (`Sources/Originals/` неприкосновенен).
3. Не делаем многораундовых дебатов агентов (`> 1–2` итераций) — только изолированные независимые роли без *herding*-эффекта.
4. Не добавляем лишних ручных экранов подтверждения в UI для рабочих синтезов/саммари/отчётов — вместо этого опираемся на `Core Gate + Critic PASS + защита manual=true + атомарный ops undo`.
5. Сохраняем zero-dependency ядро (`dependencies = []`, `0` прямых вызовов LLM API из `second_brain/`).

---

## 6. Последовательность внедрения и критерии перехода

```mermaid
flowchart LR
    MA0["MA-0: Единый evidence-pack/v1 + evidence verify + Baseline A/B"] --> MA1["MA-1: Профиль report (brain-report + weekly-review, Critic по умолчанию)"]
    MA0 --> MA2a["MA-2a: Core inbox pre-match (активный словарь, 0 токенов)"]
    MA1 --> MA3["MA-3: Профиль brief (весь PM, Гант, ## Коротко, gantt-report --fragments)"]
    MA2a --> MA2b["MA-2b: Поток 2 brain-intake (оконный intake-extract/v1 + abstain)"]
    MA1 --> MA4["MA-4: Профиль analysis (brain-analyze + Adversarial Challenger)"]
    MA2b --> MA5["MA-5: Профиль M5 Pro + паспорта в #ops + задел Этапа 5"]
    MA3 --> MA5
    MA4 --> MA5
```

| Этап | Главная ценность | Изменения в ядре Python | Изменения в навыках / UI | Критерий перехода |
|---|---|---|---|---|
| **`MA-0`** | Один движок IR на весь Поток 1 + база замеров | `core/evidence_pack.py`, `vault/evidence_verify.py`, CLI `evidence verify` | Методика Blind A/B | `evidence verify` зелёный, зафиксирован Baseline |
| **`MA-1`** | Отчёты и обзоры без выдуманных фактов (автозапись после `Critic PASS`) | `--merge` в `evidence verify`, `--evidence-hash` в `report-save` | `brain-report`, `brain-weekly-review`, `synthesis-pipeline.md` | `Unsupported Claim Rate → 0`, Blind A/B `Net Lift > 0`, `ops undo` работает |
| **`MA-2a`** | Мгновенная подсказка активного словаря при любом разборе | `inbox/glossary_prematch.py`, CLI `inbox pre-match` | `brain-intake/SKILL.md` | `0` подстановок `proposed`, `0` правок оригинала |
| **`MA-2b`** | Авторазбор часовых созвонов без потерь хвоста и ASR-фантазий | `inbox/extract_verify.py`, CLI `inbox verify-extract` | `brain-intake/references/transcript-pipeline.md` | `ASR Over-Correction == 0%`, отмены в хвосте пойманы, injection заблокирован |
| **`MA-3`** | Единая автоприёмка сжатых саммари для всего PM и Ганта | Переиспользование `gantt_brief_format.py`, `report_fragments.py` + пакетный `opId` | `brain-plan/references/gantt.md`, `brain-record`, `brain-vault` | `0` Level Inflation / Caveat Drop / перезаписей `manual=true`, `ops undo` работает |
| **`MA-4`** | Расследования инцидентов без уверенных ложных диагнозов | Проверка `hypotheses[]` и запрет `confirmed` при gaps в `evidence verify` | `brain-analyze`, `brain-delegate` | `0%` ложных `confirmed` диагнозов на `M1–M6` / `O1–O6` |
| **`MA-5`** | Предсказуемость на M5 Pro 48 ГБ и аудит автозаписи в `#ops` | Бюджеты IR + метаданные паспорта в `#ops` | Бейджи IR в `#ops` + `local-agents-harness-guide.md` | Проверен `concurrency: 1` и E2E веб-панели |
