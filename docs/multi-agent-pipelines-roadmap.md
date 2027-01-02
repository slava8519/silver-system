---
type: doc
schema_version: 1
updated: 2027-01-02
status: proposed
---

# Роадмап: Единые многоагентные конвейеры и формализованные IR в Second Brain (`MA-0`–`MA-5`)

> **Синхронизация с аудитом (02.01.2027):** эта редакция полностью учитывает инженерный аудит [multi-agent-pipelines-audit.md](multi-agent-pipelines-audit.md) — включая 3 обязательные гарантии автоматической записи (привязка `Critic PASS` к конечному результату `irHash` + `outputHash`, сквозной контроль видимости ядром на каждом переходе и единая отменяемая журнальная операция `run_journaled_op` + `ops undo` с первого выпуска `MA-1`), перенос бюджетов `stdin` (`65 536` Б) и лимитов конечных команд в `MA-0`, точную матрицу поддерживаемых карточек в `MA-3`, границы пакетов и требования к поставке навыков.
>
> **Ключевой принцип:** вместо разрозненных конвейеров во всём Second Brain строятся ровно **два универсальных многоагентных потока** поверх **zero-dependency Python-ядра** (`dependencies = []`, `0` LLM-вызовов в ядре):
> 1. **Поток 1 — Единый конвейер синтеза и сжатия (`Evidence Synthesis Pipeline`):** один предметно-нейтральный IR `evidence-pack/v1` + одна детерминированная проверка ядра `evidence verify` + 3 сменных профиля (`report`, `brief`, `analysis`). Одинаково работает во всех направлениях хранилища (ИТ-менеджмент, парфюмерия, личная жизнь, исследования).
> 2. **Поток 2 — Входящий конвейер извлечения (`Inbound Extraction Pipeline`):** IR `intake-extract/v1` + детерминированные `inbox-pre-match` и `inbox-verify-extract` для длинных и шумных ASR-транскриптов / голосовых заметок без изменения оригиналов.
>
> *(Специализированные контуры — гейт ситуативных навыков [skill-gate.md](../.agents/skills/brain-personalize/references/skill-gate.md) и разработка кода [brain-dev](../.agents/skills/brain-dev/SKILL.md) — сохраняются без изменений и органично дополняют эту систему.)*

## Согласованные решения владельца (02.01.2027)

1. **Порядок старта (согласовано):** начинаем с **`MA-0`** и **параллельно `MA-2a`** (`inbox-pre-match` по активному словарю в ядре, `0` токенов), затем **`MA-1`** (профиль `report` + единая отменяемая автозапись и Blind A/B на трёх направлениях).
2. **Независимый Critic (согласовано):** включён **по умолчанию для всех выпусков отчётов, включая серийные** (и для всех запусков конвейера по профилям `brief` и `analysis`).
3. **Пороги каскадирования (согласовано):** на этапах `MA-0..MA-2` держим откалиброванные дефолты в профилях навыков (`cloud` / `local`) + одноразовое переопределение фразой в чате, не перегружая веб-панель числовыми крутилками; при подтверждённой потребности в `MA-5` добавляется один 3-позиционный режим (`авто` / `всегда конвейер` / `всегда 1 агент`), не отключающий обязательные проверки.
4. **Автоматическое применение без дополнительного подтверждения в UI (согласовано):** в интерактивных запросах владельца конвейеры `MA-1..MA-4` **не требуют ручного экрана подтверждения в `#drafts`**. После прохождения детерминированного барьера ядра (`Core Gate PASS`) и привязанного к конечному результату `Critic PASS` изменения применяются автоматически **одной атомарной журнальной операцией (`run_journaled_op`)** с рабочим **`ops undo`**, неприкосновенностью защищённых полей (`manual`/`protected`) и жёстким стопом на любом провале гейта. *(Запрос на просмотр/превью не даёт разрешения на запись; сохранение выпуска не означает отправку адресату; фоновый `schedule-run`, `glossary-triage`, `skill-migration` и эскалация `vault`/`deliverable` навыков сохраняют свои правила подтверждения.)*
5. **Полная доменная нейтральность (согласовано, по `AGENTS.md`):** ядро и схемы IR не завязаны на ИТ или корпоративный менеджмент. Поля планирования/Ганта (`planning`) и технические атрибуты источников (`sourceMeta`: `sourceKey`, `utcWindow`, `codeSha`) — строго опциональные блоки. Предметные правила (например, дозировка, мацерация и IFRA в «Парфюмерии» или референсы анализов в «Личном») приходят из **активного словаря** и **ситуативных навыков (`skill-spec/v2`)** выбранного направления. Все этапы `MA-0..MA-4` принимаются на **трёх сосуществующих синтетических направлениях** (ИТ, Личное, Парфюмерия).

---

## 1. Три обязательные гарантии автоматической записи и архитектурные инварианты

### 1.1. Три гарантии автозаписи (закладываются в `MA-0` и доказываются в `MA-1`)

1. **Привязка вердикта Critic к конечному результату (`irHash` + `outputHash`):**
   - Координатор фиксирует намерение владельца, режим, получателя, область, цель, разрешённые поля и ревизии.
   - Ядро проверяет входной IR и возвращает канонический проверенный пакет (либо ссылку на его проверенную версию), пробелы и **`irHash`** (используем [строгий JSON](../second_brain/core/primitives.py#L100-L118) и [каноническое хеширование](../second_brain/core/primitives.py#L47-L79); существующее поле [`evidence_hash` в `report_content.py`](../second_brain/reports/report_content.py#L360-L387) для списка источников не перегружаем).
   - Writer / Aggregator готовит окончательный текст или пакет действий со ссылками на конкретные ID фактов; ядро проверяет применимость, лимиты и формат и фиксирует **`outputHash`** (включая изменения карточек и итоговый текст для получателя).
   - Независимый Critic в чистом контексте сверяет именно этот конечный результат с основаниями и возвращает структурированный вердикт (`irHash`, `outputHash`, `profile`, `purpose`, `protocolVersion`, `verdict`). После любой правки проверка повторяется.
   - Перед записью ядро повторно сверяет оба хеша и ревизии под блокировкой. **Граница доверия:** ядро доказывает соответствие вердикта проверяемым данным, а реальную изоляцию запуска субагента обеспечивает AI-клиент; обычный ручной путь не получает отметки о проверке конвейером.

2. **Сквозной контроль видимости ядром на каждом переходе:**
   - Видимость определяет **только ядро** по живому источнику (переиспользуя [report_sources.py](../second_brain/reports/report_sources.py#L50-L124), [ops_visibility.py](../second_brain/vault/ops_visibility.py#L69-L124) и [egress_policy.py](../second_brain/vault/egress_policy.py#L146-L181)); маркер `"shared"` от исполнителя не расширяет доступ.
   - Проверяются **все** каналы утечки: личные строки в смешанных оригиналах, прошлые выпуски, `gaps.detail`, `attributes`, подсказки словаря, вопросы, сообщения об ошибках, квитанции, `#ops` и **итоговый рендер для получателя** (отдельно от локальной версии с основаниями, т. к. [report_content.py](../second_brain/reports/report_content.py#L198-L217) добавляет цитаты и ссылки).
   - В `MA-2b` в Window Extractor не передаётся полный ответ [inbox-prepare-chunk](../second_brain/inbox/inbox_chunks.py#L63-L82) со справочниками людей/владельца — только явный allowlist разрешённых строк с координатами и безопасными подсказками, с [маскированием](../second_brain/inbox/inbox_chunk_session.py#L209-L222) *до* поиска терминов.
   - Для ситуативных навыков хранятся не только `resolvedSkillIds[]`, а точный запрос `candidates → resolve`, `selectionRevision`, голоса и версии с обязательным [`context verify`](../.agents/skills/brain-personalize/references/context-skills.md#L74-L92) перед записью (с соблюдением приоритета целей `report_series` / закрытого плана и без смешивания правил разных целей при слиянии).

3. **Одна атомарная отменяемая операция (`run_journaled_op` + `ops undo`) с первого выпуска `MA-1`:**
   - Прямые команды `report-save`, `weekly-review --save`, `inbox-apply-chunk`, `project-update`, `gantt-edit`, `gantt-report --fragments` переводятся на единый журнальный контур ([`run_journaled_op`](../second_brain/vault/ops_common.py#L290-L337) + [plan_transaction.py](../second_brain/core/plan_transaction.py#L28-L54)) и добавляются в [`SUPPORTED_UNDO_COMMANDS`](../second_brain/vault/ops_undo.py#L17-L25).
   - Минимальный паспорт операции (`irHash`, `outputHash`, `profile`, `criticVerdict`) сохраняется в журнале с первого применения `MA-1` (визуальное оформление и фильтры в `#ops` дорабатываются в `MA-5`).
   - При записи нескольких изменений в один файл состояния (например, `brief` плана + `gantt-report --fragments`, делящие общую ревизию плана) изменения сводятся в **одну итоговую версию** внутри одной транзакции (исключая ложный конфликт ревизий и частичную запись).
   - При откате выпуска отчёта не удаляется встроенный шаблон, если от него уже зависит другой выпуск; при новой ручной правке после записи `ops undo` сообщает конфликт и сохраняет ручную правку.

### 1.2. Общие архитектурные инварианты

1. **Request Cascading (1 агент по умолчанию):** на точечных операциях (1 карточка, 1 дата, 1 факт, короткое входящее `<= 150` строк **и** `< 3` фактических окон) всегда работает 1 агент (`A0/A1`).
2. **Единый 4-принципный стандарт IR:** компактный строгий JSON; жёсткое якорение на неизменяемый первоисточник (`{path, line, quote}` + `ref`/digest либо структурированное внешнее наблюдение); явный статус воздержания (`abstain` / `gaps[]`); приватный барьер на уровне ядра.
3. **Неприкосновенность оригиналов (`Sources/Originals/`):** транскрипты, голосовые расшифровки и цитаты никогда не переписываются корректорами.
4. **Совместимость с локальными моделями (Apple M5 Pro 48 ГБ):** режим `concurrency: 1` (последовательное выполнение ролей в чистых окнах контекста, [local-agent-research-spec.md](local-agent-research-spec.md), [local-agents-harness-guide.md](local-agents-harness-guide.md)).

```mermaid
flowchart LR
    Req["Интерактивный запрос владельца"] --> Router{"Порог каскадирования"}
    Router -->|"Точечный / короткий"| Single["1 агент (A0/A1) + CLI"]
    Router -->|"Синтез / сжатие / отчёт / разбор"| P1["Поток 1: Evidence Synthesis Pipeline"]
    Router -->|"Длинный ASR (> 150 строк или >= 3 окон)"| P2["Поток 2: Inbound Extraction Pipeline"]

    P1 --> C1["Collector(s) → evidence-pack/v1"]
    C1 --> G1["Core Gate: evidence verify (цитаты, лимиты, видимость, manual, irHash)"]
    G1 -->|"PASS + irHash"| S1["Synthesizer (чистый контекст: report | brief | analysis)"]
    S1 --> F1["Core Output Gate (формат, лимиты, видимость рендера, outputHash)"]
    F1 --> CR1["Isolated Critic / Challenger (связывает irHash + outputHash)"]
    CR1 -->|"PASS"| A1["Атомарный run_journaled_op (сверка обоих хешей + ревизий → opId + ops undo)"]

    P2 --> PM["Core: inbox-pre-match (маскирование + активный словарь, 0 токенов)"]
    PM --> W2["Window Extractors (allowlist строк) → intake-extract/v1 + abstain"]
    W2 --> G2["Core Gate: inbox-verify-extract (verbatimQuote, даты, запрет proposed, irHash)"]
    G2 -->|"PASS"| AG["Cross-Window Aggregator (сводный пакет + outputHash)"]
    AG --> CR2["Isolated Critic (связывает irHash + outputHash)"]
    CR2 -->|"PASS"| A2["Атомарный inbox-apply (opId + ops undo)"]
```

---

## 2. Полная матрица покрытия продукта

| Контур продукта | Поток и профиль | Порог включения конвейера | IR и барьер ядра | Режим записи и отката |
|---|---|---|---|---|
| **Отчёты, серии и квартальные отчёты** (`brain-report`) | **Поток 1 · `report`** (`MA-1`) | Все выпуски отчётов, включая серийные и квартальные серии (Critic включён по умолчанию) | `evidence-pack/v1` + `evidence verify` (`<= 60` цитат) + `outputHash` | Автоматически через `run_journaled_op` (`opId`, `ops undo`; без удаления общего шаблона) |
| **Недельные обзоры закрытого плана** (`brain-weekly-review`, строго `1–7` дней) | **Поток 1 · `report`** (`MA-1`, `--merge`) | Любой недельный обзор закрытого плана (`>= 3` направлений — fan-out по направлениям) | `evidence-pack/v1` + `evidence verify --merge` + проверка `prepare_weekly_review_plan` / секции синтеза | Автоматически в чате (`opId`, `ops undo`; возврат старого выпуска не получает новый PASS); `schedule-run` оставляет `owner_review` |
| **Сводки карточек, PM, Гант и исследовательские проекты** (`Directions`, `Projects`, `Plans`, `Objectives`, `KRs`, `Groups`, `Initiatives`, `Tasks`, `gantt-report --fragments`) | **Поток 1 · `brief`** (`MA-3`) | `gantt-report --fragments`; карточка с `>= 5` событиями/наблюдениями или `>= 2` дочерними сущностями; массовое обновление `>= 3` карточек | `evidence-pack/v1` + структурная проверка полей и сборка текста в ядре (`<= 8` ссылок/поле) + защита `manual`/`protected` на уровне поля | Автоматически одной журнальной операцией (сведение общей ревизии плана, `opId`, `ops undo`); `Notes` и `shared Person` — предложение до отдельной защищённой операции |
| **Расследования, сравнения и разбор причин** (`brain-analyze` + `brain-delegate`) | **Поток 1 · `analysis`** (`MA-4`) | Любой разбор причин/аномалий и сравнение вариантов с конкурирующими гипотезами (ИТ, парфюмерия, личное) | `evidence-pack/v1` (локальные цитаты + внешние наблюдения + `hypotheses[]`) + `evidence verify` + R3.4 при Gateway | Вывод в чат; по запросу — `analysis/v1` (при 1 проверенном окружении) либо обычная заметка (`opId`, `ops undo`) |
| **Длинные ASR-транскрипты, лекции и голосовые заметки** (`brain-intake`) | **Поток 2 · Inbound** (`MA-2`) | `MA-2a` (`inbox-pre-match`) — **для всех** материалов; `MA-2b` — при `> 150` строк **или** `>= 3` фактических окон | `intake-extract/v1` + `inbox-pre-match` + `inbox-verify-extract` + `outputHash` + Critic | Атомарная журнальная запись последствий материала (`opId`, `ops undo`); `abstain` → вопросы/бэклог; обновление `>= 3` сводок через `MA-3` |
| **Ситуативные навыки** (`brain-personalize`), **код** (`brain-dev`), **Gateway** (`brain-gateway`) | **Уже реализовано** | По действующим правилам навыков | `skill-spec/v2` + `GateReport` / Allowlist `Handoff` / R3.4 | Без изменений |
| **Точечные операции** (`brain-ask`, `brain-overview`, `brain-person`, точечные `task-due`/`task-forecast`/`plan-add`, 1 простое `## Коротко`, короткий `brain-intake` `<= 150` строк и `< 3` окон, `glossary-triage`) | **НЕ переводим на multi-agent** | Всегда **1 агент (`A0/A1`)** | Штатные ревизии, `verify-citations`, `check` | Штатно, максимальная скорость |

---

## 3. Единые IR-контракты, бюджеты и детерминированные команды ядра

### 3.1. Бюджеты `stdin` (`65 536` Б) и поэтапное слияние (решается в `MA-0`, не в `MA-5`)

Действующий читатель [`stdin_json.py`](../second_brain/interfaces/cli/stdin_json.py#L12-L48) ограничен **`65 536` Б**: два пакета по 32 КиБ или три по 24 КиБ в одном JSON вызывают `payload_too_large`, а 20 окон длинного транскрипта дали бы до 480 КиБ на входе агрегатора. Поэтому в `MA-0` сразу закладываются:
- **Компактные лимиты одного пакета:** единичный `evidence-pack/v1` `<= 32 KiB`, единичное окно `intake-extract/v1` `<= 24 KiB` (с проверкой через `core.text_utils.json_utf8_bytes`).
- **Ссылочное поэтапное слияние вместо «мега-JSON»:** `evidence verify` сохраняет канонический проверенный пакет во временный буфер сессии / по ID (`verifiedPackId` + `irHash`), а `evidence verify --merge` принимает список `verifiedPackIds[]` (десятки байт на ID, безопасно укладывается в `65 536` Б!), проверяет совместимость `profile`/`purpose`/`audience`/`period`/`timezone`/`asOf`/снимка, перенумеровывает локальные `factId` со всеми ссылками (два `F01` из разных пакетов не тождественны!) и возвращает объединённый канонический пакет + новый `irHash`.
- **Контроль лимитов конечных команд *до* Writer:** `evidence verify` сверяет число цитат с лимитом целевой команды (`<= 60` в [report_sources.py](../second_brain/reports/report_sources.py#L209-L213), `<= 8` на поле карточки в [evidence.py](../second_brain/core/evidence.py#L290-L319), цитата `<= 600` знаков) — при превышении возвращает явное ограничение/разбиение вместо тихой обрезки.

### 3.2. `evidence-pack/v1` (Поток 1 — доменно-нейтральный IR для `report`, `brief`, `analysis`)

```json
{
  "schemaVersion": "evidence-pack/v1",
  "profile": "brief",
  "meta": {
    "audience": "owner",
    "purpose": "owner",
    "directionId": "dir-perfumery",
    "period": {"start": "2026-11-01", "end": "2026-11-30", "dateField": "event"},
    "asOf": "2026-12-01",
    "templateId": null,
    "templateVersion": null,
    "seriesId": null,
    "previousIssueId": null,
    "skillSelection": null
  },
  "targets": [
    {
      "targetId": "proj-cedar-trials",
      "kind": "project",
      "level": 1,
      "parentId": "dir-perfumery",
      "protectedFields": [],
      "attributes": {"domain": "perfumery", "stage": "maceration"},
      "planning": null
    }
  ],
  "coverage": {
    "queryParams": {"directionId": "dir-perfumery"},
    "datedMatches": 14,
    "datedEntries": 18,
    "distinctFactCount": 14,
    "undatedEvents": 1,
    "incompleteSources": [],
    "warnings": []
  },
  "glossaryOutputForms": [
    {"term": "Iso E Super", "outputForm": "Iso E Super", "glossaryId": "gl-uuid", "revision": "rev-hex"}
  ],
  "facts": [
    {
      "factId": "F01",
      "sourceKind": "local_quote",
      "vaultFactId": null,
      "level": "project",
      "targetIds": ["proj-cedar-trials"],
      "eventDate": "2026-11-12",
      "reportedDate": "2026-11-12",
      "dateBasis": "explicit",
      "category": "measurement",
      "claim": "Проба №8 с 1.2% Iso E Super после 6 недель мацерации держится на блоттере 8 ч, на коже — 2 ч.",
      "measurement": {"metric": "стойкость на коже", "value": 2, "unit": "ч", "condition": "6 нед. мацерации, 1.2% Iso E Super"},
      "owner": null,
      "source": {
        "recordId": "note-uuid",
        "path": "Notes/Кедровые пробы — журнал.md",
        "line": 42,
        "quote": "Проба №8 (1.2% Iso E Super, 6 недель): блоттер 8 ч, кожа 2 ч",
        "ref": "verified-line-ref"
      },
      "externalObservation": null,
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

**Ключевые уточнения контракта (по аудиту):**
- У каждого факта в `evidence-pack/v1` обязательно заполнено живое основание: либо `sourceKind: "local_quote"` (`recordId`, `path`, `line`, `quote <= 600`, `ref`/digest), либо `sourceKind: "external_observation"` (`externalObservation`: окружение, источник, объект, окно/версия, время, единица, ограничения, скрытые данные, признаки неполноты, базовое окно при сравнении). Ссылка только на локальный `factId` допустима *внутри вывода Writer*, но никогда не заменяет основание в самом IR.
- Поле `visibility` не доверяется исполнителю — ядро вычисляет доступность каждого источника/архива/прошлого выпуска и отсеивает закрытые данные (включая `gaps.detail` и `attributes`).
- `meta.skillSelection` хранит параметры `candidates → resolve`, `selectionRevision`, голоса и версии выбранных `skill-spec/v2` для обязательного `context verify` перед записью.
- При повторе `vaultFactId` в двух проектах сохраняются все различные последствия и подтверждения ([gantt_group_cards.py](../second_brain/planning/gantt_group_cards.py#L211-L245)); события не склеиваются по похожему тексту; `distinctFactCount: null` сохраняется при недостаточной истории ([weekly_evidence.py](../second_brain/reports/weekly_evidence.py#L472-L480)).
- Опциональные блоки: `targets[].planning` (для плановых/Гант-карточек), `facts[].measurement` (`metric`, `value`, `unit`, `condition`), `facts[].externalObservation`, `facts[].escalationCandidate` (только для `gantt-report --fragments`).

### 3.3. `intake-extract/v1` (Поток 2 — длинные ASR-транскрипты)

```json
{
  "schemaVersion": "intake-extract/v1",
  "originalId": "orig-uuid",
  "originalDigest": "sha256:...",
  "chunkId": "chunk-01",
  "window": {"startLine": 1, "endLine": 180, "reviewLines": [1, 180], "complete": true},
  "termResolutions": [
    {
      "resId": "T01", "line": 42, "span": [18, 27], "rawSpan": "собордерс",
      "canonicalTerm": "/api/app/sub-orders/v2/detail", "outputForm": "/api/app/sub-orders/v2/detail",
      "glossaryId": "b97949ec-...", "glossaryRevision": "rev-hex", "scope": "vault",
      "status": "glossary_active"
    },
    {
      "resId": "T02", "line": 65, "span": [12, 18], "rawSpan": "БМС-ку",
      "canonicalTerm": null, "outputForm": null, "glossaryId": null, "glossaryRevision": null, "scope": null,
      "status": "abstain",
      "proposedQuestion": "Что имелось в виду под «БМС-ку» в контексте покрытия профиля нагрузки?"
    }
  ],
  "events": [
    {
      "localId": "W1-E1",
      "line": 83,
      "verbatimQuote": "решили перенести проверку в четверг",
      "speaker": "Антон Ващенко",
      "eventDate": "2027-01-07",
      "dateEvidence": {"expression": "в четверг", "anchorDate": "2027-01-02", "relation": "after"},
      "reportedDate": "2027-01-02",
      "kind": "decision",
      "termRefIds": ["T01"],
      "normalizedSummary": "Проверку перенесли на 2027-01-07 (связанный термин T01 из строки 42).",
      "candidateTargets": [{"kind": "project", "id": "proj-stress-prod"}],
      "supersedesLocalId": null,
      "disposition": "apply",
      "uncertainty": null
    }
  ],
  "peopleFacts": []
}
```

**Две детерминированные команды ядра (имена через дефис, не ломающие `second-brain inbox` без подкоманды в [intake_cli.py](../second_brain/interfaces/cli/intake_cli.py#L40-L41)):**
- `inbox-pre-match --file "Inbox/meeting.md" [--direction ID] [--project ID]` — применяет маскирование до поиска терминов, вызывает словарь с `includeProposed=false` (`project → direction → vault`, учитывая отключение/повреждение/`needs_review`), отдаёт `lineHints` с точным `span`, версией и `outputForm` без изменения файла.
- `inbox-verify-extract --stdin` — проверяет `verbatimQuote` по строкам оригинала, валидность каждого `glossary_active` (`span`, версия, `termRefIds`, запрет `proposed`), календарные основания по действующему контракту [event_calendar.py](../second_brain/core/event_calendar.py#L61-L79) / [calendar_phrases.py](../second_brain/core/calendar_phrases.py#L20-L35) (без правки цитаты!), завершённость `reviewLines` / `nextColumn`, явную квалификацию `disposition` (`apply` | `context` | `abstain` | `superseded` | `source_pending` | `source_restricted`) и возвращает `irHash`.

---

## 4. Подробный поэтапный план (`MA-0` → `MA-5`)

### Этап `MA-0` (и параллельно `MA-2a`): Контракты IR, бюджеты, `evidence verify`, `inbox-pre-match` и Baseline A/B/C

**Состав работ (`MA-0`):**
1. **Ядро и границы пакетов (строго по [test_domain_boundaries.py](../tests/test_domain_boundaries.py#L17-L52)):**
   - `second_brain/core/ir_contracts.py` — чистые типы, строгий JSON-парсер, валидация схем `evidence-pack/v1` / `intake-extract/v1` / `critic-verdict/v1`, каноническое хеширование `irHash` + `outputHash` (`0` зависимостей от `vault`/`reports`/`inbox`).
   - Публичные валидаторы источников и форматов — в `reports.api` и `planning.api`; координация, доступ к словарю через [vault/api.py](../second_brain/vault/api.py#L124-L135), проверка видимости и ссылочный `--merge` — в `second_brain/vault/evidence_verify.py` (CLI `evidence verify [--merge] --stdin`).
2. **Предусловие воспроизводимости (отдельный гигиенический шаг перед замером):** зафиксировать даты в 3 OKR-тестах, чувствительных к переходу `2026 → 2027`, и перевести тест исторической миграции 10 v1-навыков в `test_skill_migration.py` на неизменную синтетическую фикстуру, оставив на копии пилота проверку целостности.
3. **Протокол слепого замера (`MA-0` Harness):**
   - Синтетические данные в одном хранилище на 3 направлениях (**ИТ, Личное, Парфюмерия**, включая одноимённые сущности и смешанный запрос) + разделённые отладочные и скрытые контрольные задания; копия живого пилота — **только для чтения** (автозапись и откат тестируются на одноразовой синтетике).
   - Покрытие всех профилей: `report` (разовый, серия, `weekly-review --merge`), `brief` (Гант/OKR, парфюмерные пробы, ремонт), `intake` (3+ окна, разорванная строка, ASR-ловушки, отмена решения в хвосте), `analysis` (доказанный ответ + неполные данные + парфюмерия/смета).
   - **Матрица сравнения:** полный **A (1 агент) vs B (1 агент + IR/ядро) vs C (конвейер + Critic)** на компактном эталонном ядре (3–6 кейсов по всем 3 направлениям, чтобы отделить вклад IR от вклада Critic) и **A vs C** на расширенном скрытом наборе — при одинаковом общем бюджете ролей, смене порядка и слепом оценщике.
   - **Метрики:** средняя доля выполненных размеченных требований и `Net Lift(C−A) > 0`, раздельные `Claim Recall`, `Unsupported Claim Rate`, 4 дефекта сжатия, `ASR Over-Correction` (цель `0%`) + `NEA`, верные/ложные подтверждения и оправданные отказы в `analysis`, входные/выходные токены реальным токенизатором и раздельное время CLI/ядра. Любая утечка, несанкционированная запись, потеря источника, подмена ручного решения или сломанный `ops undo` жёстко блокируют автоприменение независимо от среднего `Net Lift`.

**Параллельно (`MA-2a`, без зависимости от `MA-0`):**
- `second_brain/inbox/glossary_prematch.py` + координация чтения словаря через `vault` + CLI `inbox-pre-match` + флаг `--with-glossary` в `inbox-prepare-chunk`.
- Только чтение, `includeProposed=false`, маскирование до поиска терминов, `0` правок оригинала, проверка коллизий одинаковой аббревиатуры в двух направлениях, двух совпадений в одной строке и отзыва термина.

---

### Этап `MA-1`: Профиль `report` (`brain-report` + `brain-weekly-review`) и атомарная журнальная автозапись

1. **Ядро — единая отменяемая запись (Гарантии 1–3):**
   - Расширить [`SUPPORTED_UNDO_COMMANDS`](../second_brain/vault/ops_undo.py#L17-L25) и перевести `report-save` и `weekly-review --save` на `run_journaled_op` + `plan_transaction.py` (включая Markdown, состояние источников, первую запись встроенного шаблона без удаления шаблона, от которого зависит другой выпуск, и минимальный паспорт `irHash`/`outputHash`/`criticVerdict`).
   - Проверить итоговый рендер для получателя (отдельно от локальной версии с основаниями) на утечки видимости при `purpose="deliverable"`.
   - Честно развести границы: `weekly-review` работает в диапазоне `1–7` дней (проверяется подготовленный `prepare_weekly_review_plan` или отдельная проверяемая секция синтеза; возврат существующего выпуска не получает новый PASS), а **квартальные обзоры** идут через квартальную серию `brain-report`.
2. **Навыки:** обновить [brain-report/SKILL.md](../.agents/skills/brain-report/SKILL.md), [review.md](../.agents/skills/brain-report/references/review.md), [brain-weekly-review/SKILL.md](../.agents/skills/brain-weekly-review/SKILL.md) и добавить общий справочник протокола синтеза (зарегистрировав его в `skills_manifest.py` и `pyproject.toml`, обновив проверку исторических 41 файла в `test_skills_migration.py`).
   - По умолчанию **Critic (Role R3)** включён для всех выпусков отчётов (включая серийные), связывая `irHash` + `outputHash`; максимум 1 итерация автодоработки Writer'а.
3. **Приёмка и негативные тесты `MA-1`:** подмена 1 числа/единицы/отрицания/получателя/строки после `Critic PASS` (старый вердикт недействителен, 0 побочных записей); смена ревизии шаблона/словаря/навыка/прошлого выпуска; отсутствующий Critic; попытка автозаписи из `schedule-run`; контрольные маркеры приватности в смешанном оригинале, прошлом выпуске, `gaps` и ошибке; сбой в середине транзакции, повтор, конфликт при ручной правке и полный `ops undo`; `Net Lift(C−A) > 0` на трёх направлениях.

---

### Этап `MA-2b`: Оконный конвейер длинных транскриптов (`brain-intake` + `intake-extract/v1`)

1. **Устранённый порог включения:** 1 агент при `<= 150` строк **и** `< 3` фактических окон после укладки в байтовый бюджет; конвейер включается при `> 150` строк **или** `>= 3` окон (порог калибруется на замерах `MA-0`).
2. **Ядро:** `inbox-verify-extract --stdin` + подготовка всех последствий материала до первой записи в единой журнальной транзакции `run_journaled_op` (квитанция, история, состояние, карточки, `ops undo`; сохраняя прежний тест [test_inbox_draft_batch.py](../tests/test_inbox_draft_batch.py#L124-L154) для старого чернового пути).
3. **Роли субагентов:**
   - **Window Extractors:** получают *только* allowlist разрешённых строк окна (после маскирования, без справочников людей/владельца из `inbox-prepare-chunk`) + `lineHints` из `MA-2a`; жёсткое правило `abstain` на незнакомых ASR-словах.
   - **Cross-Window Aggregator + Isolated Critic:** сводит окна с контролем `chunkId`/`reviewLines`/`nextColumn`/`source_pending`/`source_restricted`, отрабатывает отмены решений в хвосте встречи (`supersedesLocalId`), проверяет отсутствие подмен `abstain`-терминов, фиксирует `outputHash` итогового пакета действий и проходит независимого Critic до атомарной записи.
   - До готовности `MA-3` зависимое массовое обновление `>= 3` сводок явно отражается как ожидающее (или выполняется отдельно), без скрытых частичных записей.
4. **Приёмка `MA-2b`:** 3 окна, 2 события, 3 цели, разорванная строка (`nextColumn`), ASR-ловушки (ИТ + парфюмерия), prompt injection внутри реплики, отмена решения в последней строке, пропущенное окно, отказ Critic, повтор, откат `ops undo` и неизменный SHA-256 оригинала.

---

### Этап `MA-3`: Профиль `brief` — Универсальное сжатие и приёмка саммари по матрице типов карточек

1. **Явная таблица поддерживаемых целей и операций:**

| Цель | Действующая операция и границы |
|---|---|
| Проект, направление | [`project-update`](../second_brain/project_records/project_updates.py#L272-L280) с защитой `manual`/`protected`, неоднозначных разделов и истории удалённой сводки на уровне поля |
| Задача, инициатива | [`gantt-edit`](../second_brain/interfaces/cli/planning_cli.py#L393-L411) по ID задачи (одна задача в 2 планах правится 1 раз; без инфляции готовности КР) |
| План, цель, КР, группа | [Редактор групп](../second_brain/planning/gantt_groups.py#L187-L217) с проверкой вида, плана, ключа группы и ревизии |
| Фрагмент отчёта Ганта | [`gantt-report --fragments`](../second_brain/planning/report_fragments.py#L105-L145) (`summary <= 200`, `blocked <= 105`, `action <= 105` раздельно; ручная скрытая `escalation` может сосуществовать с доступной `summary`) |
| Обычная заметка, общая часть карточки человека | **Ограничение:** прямой универсальной команды обновления сводки сейчас нет — до появления отдельной защищённой операции конвейер отдаёт предложение в чат (для `People/` сохраняется запрет передачи карточки исполнителю) |

2. **Структурная проверка и атомарность:**
   - Для плановых/Гант-карточек Writer отдаёт структурированные поля (`lead <= 160`, уникальные поля `Сделано → Дальше → Мешает → Риск → Срок → Решение` `<= 240` каждое, итого `<= 700`), а ядро проверяет длины/уникальность/порядок и собирает текст на языке карточки (расширяя [gantt_brief_format.py](../second_brain/planning/gantt_brief_format.py#L1-L14), в согласии с [remove-semantic-checks-spec.md](remove-semantic-checks-spec.md#L54)). Для внеплановых/исследовательских карточек (парфюмерия, личное) менеджерские поля не требуются — применяются правила активного `skill-spec/v2` направления.
   - Защита `manual`/`protected` проверяется на уровне конкретного поля *до* проверки текста; при новой правке после `Critic PASS` пакет останавливается; изменения, делящие общую ревизию плана (`brief` плана + `gantt-report --fragments`), сводятся в **одну итоговую журнальную операцию (`run_journaled_op`, `ops undo`)**.
3. **Compression Faithfulness Critic (изолированная приёмка сжатия):** сверяет `(evidence-pack/v1 + активные skill-spec/v2 ↔ итоговые поля/текст)` по 4 дефектам: `No Level Inflation`, `No Caveat Drop`, `No Escalation Drift`, `No Signal Loss`, связывая `irHash + outputHash`.

---

### Этап `MA-4`: Профиль `analysis` (`brain-analyze` + `brain-delegate` + Adversarial Challenger)

- Два чётких типа оснований в `evidence-pack/v1`: `local_quote` (цитата) и `external_observation` (окружение, источник, объект, окно/версия, время, единица, ограничения, скрытые данные, признаки неполноты, базовое окно при сравнении). Проверка формы внешнего ответа не приравнивается к истинности наблюдения; `Gateway` получает только разрешённый запрос по 1 окружению, локальный IR в Gateway не передаётся.
- Связь `supportingObsIds` / `contradictingObsIds` с существующими наблюдениями; пустое `missingEvidence` не доказывает диагноз — проверяются блокирующие пробелы гипотезы, независимость подтверждений и проверка альтернатив по [brain-analyze](../.agents/skills/brain-analyze/SKILL.md#L40-L48).
- **Adversarial Hypothesis Challenger** проверяет и итоговую формулировку *после* доработки; сохранение — только по просьбе владельца (`analysis/v1` при 1 проверенном окружении, без него — обычная заметка, с `opId` и `ops undo`).
- **Приёмка `MA-4`:** 2 копии одного источника, ссылка на чужое наблюдение, неполная телеметрия, помутнение парфюмерной пробы, расхождение сметы **плюс задачи с доказанным ответом** (чтобы постоянный `abstain` проваливал полноту). Для зачёта `M1–M6` / `O1–O6` из [local-agent-research-spec.md](local-agent-research-spec.md) требуется отдельный воспроизводимый набор и протокол прогона.

---

### Этап `MA-5`: Наблюдаемость в `#ops`, локальная калибровка M5 Pro и задел Этапа 5

1. **Оформление и фильтры паспорта в `#ops`:** отображение сохранённого с `MA-1` паспорта (`авто · evidence-pack/v1 (report/brief/analysis) · N цитат · Critic: PASS`) и кнопка отката в 1 клик.
2. **Локальная калибровка M5 Pro 48 ГБ ([local-agents-harness-guide.md](local-agents-harness-guide.md)):** реальные замеры на `concurrency: 1` (входные токены токенизатором, холодное/тёплое время ядра и CLI раздельно, общий бюджет всех ролей), калибровка порогов `cloud` vs `local`.
3. **Опциональный 3-позиционный режим (`авто` / `всегда конвейер` / `всегда 1 агент`):** не расширяет права и никогда не присваивает `PASS` в режиме «всегда 1 агент».
4. **Совместимость с опциональным Этапом 5:** все 3 IR (`GateReport`, `evidence-pack/v1`, `intake-extract/v1`) и `critic-verdict/v1` готовы к автономному evaluator без изменения контрактов.

---

## 5. Границы и анти-паттерны

1. Не переводим на multi-agent точечные операции (`brain-ask`, `brain-overview`, `brain-person`, точечные `task-due`/`task-forecast`/`plan-add`, 1 простое `## Коротко`, короткий `brain-intake` `<= 150` строк и `< 3` окон, `glossary-triage`).
2. Не переписываем исходные тексты транскриптов (`Sources/Originals/` неприкосновенен).
3. Не делаем многораундовых дебатов агентов (`> 1–2` итераций) и не передаём необработанную прозу без координат.
4. Не вводим ручных экранов подтверждения в UI для рабочих синтезов/саммари/отчётов — безопасность обеспечивается тремя гарантиями §1.1 (`irHash + outputHash`, сквозная видимость ядра, атомарный `run_journaled_op + ops undo` + защита `manual`/`protected`).
5. Сохраняем zero-dependency ядро (`dependencies = []`, `0` LLM-вызовов в `second_brain/`), границы модулей [test_domain_boundaries.py](../tests/test_domain_boundaries.py) и реестр поставки навыков ([skills_manifest.py](../second_brain/vault/skills_manifest.py), [pyproject.toml](../pyproject.toml), обновление исторического счётчика в [test_skills_migration.py](../tests/test_skills_migration.py)).

---

## 6. Порядок поставки и критерии перехода

```mermaid
flowchart LR
    MA0["MA-0: IR-контракты, бюджеты stdin, evidence verify + ссылочный --merge, Baseline A/B/C"] --> MA1["MA-1: Профиль report + run_journaled_op/ops undo + irHash/outputHash (Critic по умолчанию)"]
    MA2a["MA-2a (параллельно с MA-0): Core inbox-pre-match (активный словарь, 0 токенов)"] --> MA2b["MA-2b: Поток 2 brain-intake (оконный intake-extract/v1 + abstain + атомарная запись)"]
    MA1 --> MA2b
    MA1 --> MA3["MA-3: Профиль brief (матрица PM/Гант, структурные поля, Compression Critic, единая ревизия плана)"]
    MA1 --> MA4["MA-4: Профиль analysis (local_quote + external_observation + Adversarial Challenger)"]
    MA2b --> MA5["MA-5: Паспорт в #ops, локальная калибровка M5 Pro, задел Этапа 5"]
    MA3 --> MA5
    MA4 --> MA5
```

| Очерёдность | Состав этапа | Критерий перехода |
|---|---|---|
| **1. `MA-0` и параллельно `MA-2a`** | Чистые типы/хеши в `core/`, `evidence verify` + ссылочный `--merge` (укладывается в `65 536` Б `stdin`), лимиты конечных команд (`60`/`8`/`600`), Baseline A/B/C на 3 направлениях. Параллельно `inbox-pre-match` (`includeProposed=false`, маскирование) | Отрицательные тесты и сравнимый Baseline на ИТ/Личном/Парфюмерии; `0` подмен оригинала и `proposed` |
| **2. `MA-1`** | Профиль `report` (`brain-report` + `weekly-review` `1–7` дн. + квартальная серия), связка `irHash + outputHash`, сквозная видимость рендера, `run_journaled_op` + `ops undo` с первого выпуска | Для каждого пути доказаны привязка PASS, видимость, повтор, конфликт и откат; `Net Lift(C−A) > 0` |
| **3. `MA-2b`** | Оконный `intake-extract/v1`, `inbox-verify-extract`, Critic по итоговому пакету действий, единая атомарная запись материала | 3 окна + разорванная строка + ASR-ловушки (`0%` over-correction) + injection + отмена на последней строке + `ops undo` |
| **4. `MA-3` и `MA-4`** | Профиль `brief` (матрица типов, структурная сборка `gantt_brief_format.py`, сведение общей ревизии плана, 4 проверки сжатия) и профиль `analysis` (локальные + внешние наблюдения, Challenger + задачи с доказанным ответом) | Для каждого типа проверена защита `manual`/`protected`, конфликт ревизии, `ops undo`, `Net Lift(C−A) > 0` и полнота доказанных диагнозов |
| **5. `MA-5`** | Оформление паспортов и фильтров в `#ops`, калибровка `concurrency: 1` на M5 Pro, опциональный 3-позиционный режим | Сквозная проверка в веб-панели до отката; режимы не ослабляют обязательные проверки |
