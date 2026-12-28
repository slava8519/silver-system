---
type: doc
schema_version: 1
updated: 2026-12-28
status: ready-for-development
baseline_commit: fe1cccaa89ef
scope: okr-kr-types-metrics-draft-lifecycle
source_tz:
  - /Users/unknown_ru/vaults/perfqa-pilot/Notes/Second Brain — ТЗ на типы КР и отображение метрик в OKR.md
  - /Users/unknown_ru/vaults/perfqa-pilot/Notes/Second Brain — ТЗ на жизненный цикл драфта OKR и удобство планирования квартала.md
title: "Second Brain — Спецификация типов КР, метрик, жизненного цикла драфта OKR и планирования квартала"
---

# Second Brain — Спецификация типов КР, метрик, жизненного цикла драфта OKR и планирования квартала

> Единая согласованная спецификация, готовая к передаче в разработку. Объединяет спецификацию типов КР, метрик, математической модели `okr-progress` и чистого показа драфта с ТЗ на жизненный цикл черновика OKR и удобство планирования квартала (волны P0–P2). Все ссылки на кодовую базу, номера строк, маршруты и схемы выверены по коммиту `fe1ccca`.

---

## §1. Назначение, продуктовые решения и границы

### 1.1 Цель доработки
Сделать сборку, защиту, ведение и закрытие квартального OKR-плана целостным, предсказуемым и визуально чистым процессом:

1. **Три явных, визуально и семантически различимых типа ключевых результатов (`krKind`):**
   - **Ежемесячная метрика** (`monthly_metric`) — регулярное обязательство с помесячным контролем по 1–3 числовым критериям в пределах каждого месяца квартала.
   - **Квартальная метрика** (`quarterly_metric`) — измеримый порог, достигаемый в пределах квартала (с опциональным помесячным трендом наблюдений).
   - **Проектный КР** (`deadline`) — поставка/результат к согласованной дате, месяцу или кварталу сдачи.
2. **Полный жизненный цикл черновика плана (`draft → active → closed`) и явный период:**
   - отделение незапущенного черновика (`draft`) от действующего плана (`active`) и закрытого снимка (`closed`);
   - независимые метаданные `period` (`YYYY-Q[1-4]`), `start`, `end` без парсинга заголовка (с fallback для legacy);
   - фиксация исходного состава (`baselineComposition`) строго в момент `plan-activate`;
   - отсутствие конфликта `resolve_active_plan_id()` при наличии черновика рядом с активным планом.
3. **Полный CRUD и рефакторинг OKR-дерева:**
   - удаление/архивирование черновых `key_result`, `objective`, `plan` через `--preview` → `--token` с сохранением общих карточек задач и контекстных проектов;
   - перенос КР между целями в одном плане (`okr-move`, включая смену направления с `--allow-direction-change`, без ложных межплановых `resultTransfers` и `decisions`);
   - переименование плана (`plan-rename`), переименование и чистое удаление критериев без замеров (`okr-criterion-rename`, `okr-criterion-delete`);
   - явный порядок целей и КР (`planOrder` в состоянии плана) внутри `krKind`-полос с опциональным `--sync-filename`.
4. **Чистота «Отчёта» (`gantt-report` v2) и режима «Показ» + паритет Web UI ↔ API/CLI:**
   - закреплённые метрические полосы над проектными КР, одновременный показ всех 3 месяцев в `monthly_metric`, быстрый ввод замера по клику;
   - автоматический чистый показ драфта (`draftShowMode`) и ручной `?draft=1`, бейджи веса КР, подавление дубля `dueQuarter === plan.period`, единое `Запланировано` до старта квартала;
   - полный паритет Web UI для критериев, аллокаторов весов (`Σ = 100%`), быстрых действий в Отчёте и единой расширенной формы создания/редактирования КР.
5. **Безопасность, эргономика CLI и квартальный переход:**
   - покрытие OKR-мутаций и `plan.close` журналом `ops` и откатом `ops undo`;
   - единый контракт `--owner-confirmed --reason` в `gantt-outcome`;
   - одношаговый `okr-create`, пакетный `okr-weights` и мастер переноса квартала `plan-carryover`.

### 1.2 Ключевые продуктовые решения
1. **Взвешенные метрики остаются на уровне КР:** регулярные и квартальные метрики с весом (`weights.objective`) остаются полноценными карточками КР. Веса целей в плане не вводятся — прогресс плана по `okr_readiness.py` остаётся невзвешенным средним `mean_progress` по включённым целям.
2. **Наблюдаемые метрики уровня Цели (`objective.metrics`, `weight = 0`):**
   - Привязка критерия через `gantt-metric --owner objective` (`Settings/State/plans/<plan_id>.json -> metricBindings`) допустима **исключительно** как контекстный наблюдаемый индикатор Цели (`weight = 0`).
   - В `okr_readiness.py:605` (`enrich_board`) вызов `apply_result_readiness(goal, goal_metrics, "results")` для перезаписи расчёта дочерних КР отключается; legacy-событие `mode: "metric"` на `"objective/<id>"` игнорируется при расчёте `goal["progress"]`.
   - В `result_readiness.py:12–27` (`owned_criteria`) и `okr_readiness.py:590–594` критерии с `owner="objective"` **не изымаются** из списка `own` своего КР — они продолжают участвовать в расчёте КР и дополнительно проецируются в `goal["metrics"]`.
   - В `okr.py:151` (`active_board`) загрузка `metric_bindings(self.root, plan_id)` выполняется **всегда** (не ограничивается условием `if metric_history or outcomes`).
   - В UI (`gantt-outcome-row.js:34–36`, где определена `acceptsMetric`, вызываемая в `gantt-metrics.js:1,86`) привязка `owner="objective"` разрешена без требования `objective.outcome.mode === "metric"`.
3. **Запрет авто-создания и компактное скрытие булевых критериев «Цель: Да»:**
   - В коде `KeyResults.create` (`okr.py:359–416`) и `resultEditor` (`gantt-okr-forms.js:121–145`) булевы критерии по умолчанию не создаются. Источником шума были явные вызовы `okr-criterion-add --kind boolean` и рендер `"Цель Да"` / `"Цель — да"` (`metric-caption.js:26,70`, `delivery_markdown.py:35`).
   - На уровне навыков (`.agents/skills/brain-plan/`) явно запретить создание формальных булевых критериев «Цель: Да» для `deadline`-КР при постановке плана; при наличии явно добавленных владельцем булевых критериев на `deadline`-КР в компактных карточках отчёта (`delivery-report.js`) и строках Ганта (`gantt-metrics.js`) они скрываются (либо выводятся нейтральным чек-индикатором без текста `Цель Да`, с полным отображением на `#okr/:id`).
4. **Область действия по интерфейсам:** локальный веб-дашборд (`Отчёт`, `Гант`, `Таблица` `#plan/:id?tab=list`, OKR-доска `#okr?plan=:id`, карточка КР `#okr/:id`, режим `Показ`), CLI (`second-brain`), HTTP API (`/api/plan*`), MCP (`plan_gantt`, `task_manage`, `okr_manage`, `plan_read`, `okr_read`), экспорт Markdown-снимков (`delivery_markdown.py`) и навыки `.agents/skills/brain-plan/`.

### 1.3 Согласование пересечений между двумя исходными ТЗ
1. **Пересечение 1 — Чистый режим показа драфта (`draftShowMode`) и `?draft=1`:**
   - Для планов в статусе `status: "draft"` чистый режим показа драфта включается **автоматически**.
   - Query-параметры `?draft=1` и `?draft=0` сохраняются как явный ручной режим предпросмотра/переключения (включая `active` планы до начала квартала и отладку активного драфта).
   - Переключатель размещается в **`.gantt-head-actions`** (не в `.period-tools`, которую скрывает `body.gantt-present .period-tools { display: none; }` в `gantt-report.css:105`), чтобы оставаться доступным в том числе в режиме `Показ`.
2. **Пересечение 2 — Явный порядок `resultOrder` и типовые полосы `krKind`:**
   - Внутри каждой цели КР сначала группируются по каноническим полосам `krKind`: `monthly_metric` → `quarterly_metric` → `deadline`.
   - Явный порядок `planOrder.resultOrder[objectiveId]` сортирует КР **внутри каждой `krKind`-полосы** (в Отчёте, Ганте при `grouping === "tree"`, Таблице и OKR-доске).
   - В Отчёте (`.period-tools`, скрыто в `Показ`) сохраняется опциональный переключатель сортировки `Порядок плана | По сроку (due)` для анализа дедлайнов без изменения `planOrder`.
3. **Пересечение 3 — Единая расширенная форма создания/редактирования КР + пакетный API:**
   - Обе спецификации сходятся в одной расширенной форме (`gantt-kr-form.js`, заменяющей усечённый `resultEditor` в `gantt-okr-forms.js:121–145`) и едином атомарном контракте: `POST /api/plan/okr/create` (под `write_lock`), одношаговом CLI `okr-create` и MCP `okr_manage(action="create_kr")`.
   - Форма и API объединяют: `objectiveId`, `title`, `weight`, `krKind`, `outcome` (`start`, `due`/`dueMonth`/`dueQuarter`, `clearDeadline`, `ownerConfirmed`, `reason`), динамический конструктор `criteria[]` (`kind in ("numeric", "boolean")`, `period`, `mode`, `unit`, `operator`, `target`, `baseline`, `ratio`, `proportional`, `monthlyTargets`, `weight`, `shortLabel`, `primary`), `contextProjectId`, `taskIds`, а также правила неразрушающего переключения `krKind`.

### 1.4 Жёсткая граница со смежным ТЗ на удаление семантических проверок
Вне области действия настоящей спецификации (отдельный документ `Second Brain — ТЗ на удаление семантических проверок.md`, не дублируется):
1. Удаление или ослабление словарных/текстовых эвристик смысла цитат (`semantic_validator`, `semantic_checks`, текстовых дубликатов, стилистики переформулировок).
2. Изменения модулей разбора входящих (`inbox/`), классификации писем/встреч, AI-анализа текста заметок (`brain-analyze`, `brain-intake`, редактуры `brain-report`).
3. Удаление общих семантических гейтов персонализации (`personalization/`) или контекстных навыков (`context_skills`).

Валидации в рамках настоящего документа ограничиваются **структурной и инвариантной целостностью OKR и планов**: форматами дат/периодов (`YYYY-MM-DD`, `YYYY-MM`, `YYYY-Q[1-4]`), ссылочной целостностью ID и Markdown-связей (`vault check --links`), математикой/циклами (`Σ весов = 100%`, запрет удаления критерия с замерами, запрет правки `closed` плана, `--owner-confirmed --reason` без фиктивных `sources`). При этом для замеров критериев **сохраняется** обязательная проверка источника (`source`: `path`, `line`, числовая цитата/дата в `check_quote` и `require_shared_sources`).

### 1.5 Верифицированная карта ограничений 0.2.0 (`HEAD fe1ccca`)
| № | Ограничение | Верифицированное место на `HEAD fe1ccca` | Требуемое решение в спецификации |
|---|---|---|---|
| **1** | Нет статуса `draft` у плана; состав считается изменённым до старта | `work/records.py:186–198` (`plan_summary` при `closed is None` возвращает `"status": "active"`), `work/records.py:231`, `planning/plan_view.py:19–20,27`, `planning/gantt_outcomes.py:45–50`, `web/gantt/gantt-outcomes.js:32–36`, `delivery-report.js:155–156` | Ввести `status: "draft" \| "active" \| "closed"`, передавать `plan_summary` в `memberships()`, добавить `plan-activate` с фиксацией `baselineComposition`, скрыть дифф состава на `draft`. |
| **2** | Нельзя удалить/архивировать карточки в `Plans/OKR/` и `Plans/` | `vault/lifecycle/common.py:24–50,234–240` (`MANAGED_FOLDERS` и `locate_managed_card` поддерживают только `Directions/`, `Notes/`, `Projects/`, `Tasks/`), `vault/check_records.py:23–46`, `vault/lifecycle/archive_delete.py:49–184` | Добавить поддержку `key_result`, `objective`, `plan` в `vault/lifecycle/` с `--preview` → `--token`, сохранением общих `Tasks/`/`Projects/` и очисткой state/ссылок (`0` битых ссылок). |
| **3** | Нельзя перенести КР между целями в одном плане | `okr/okr.py:430–455` (`assign_objective`: `437–438` `ConflictError` при существующем `objective_id`, `442–443` запрет другого `direction`, `446` не обновляет тело/веса), `planning/result_transfer.py:209–219` | Реализовать same-plan `okr-move` (с `--allow-direction-change`, переносом `weights`/`planOrder`, сохранением задач/критериев/проектов, без фейковых `decisions`/`resultTransfers` в `draft`). |
| **4** | Нет `plan-rename`, `okr-criterion-rename`, `okr-criterion-delete` | `okr/okr_editing.py:77–126` (`rename`: только `objective`, `key_result`, `task`), `okr/okr_criteria.py:104–347`, `okr/okr_criteria_events.py:195–285` | Добавить `plan-rename` (запрет на `closed`), события `rename` и `delete` в `criteriaEvents` с блокировкой удаления при наличии фактов/баз/резолюций (`-> cancelled`) и очисткой `metricBindings`. |
| **5** | Порядок целей и КР привязан к имени `.md`-файла | `core/storage.py:265–266` (`iter_markdown_paths` → `fs_ops.walk_markdown`), `okr/okr_core.py:556,576`, `okr/okr_editing.py:122–126` | Ввести `planOrder` (`objectiveOrder`, `resultOrder`) в `Settings/State/plans/<plan_id>.json`, команду `okr-order` и опциональный `--sync-filename` через `rename_move.py`. |
| **6** | JS-логика квартала и заголовок опираются на regex по названию плана | Python `planning/delivery_projection.py:45–56` (`plan_day`) **уже** читает `period`; но `delivery_projection.py:176–190` не возвращает `period`/`status`, а `web/gantt/gantt-axis.js:335–347` (`namedQuarter`, `futureReportStart`), `gantt-toolbar.js:66–73,297`, `gantt-okr-forms.js:30–36` парсят `plan.title` | Пробросить `period`, `status`, `start`, `end` в `delivery_report` и `Gantt.view`; перевести JS на хелпер `planQuarter(plan)` с fallback на `namedQuarter(plan.title)`; добавить `period`/`status` в `planEditor`. |
| **7** | Шум в Report и Present: нет веса КР, лишний `dueQuarter`, лишний `composition`, разнобой `≈0%` vs `Запланировано` | `planning/delivery_projection.py:134–141` (`_summary` без `weight`), `web/gantt/delivery-report.js:8–17,155–166`, `web/gantt/gantt-report.js`, `gantt-report.css:105` | Добавить `weight` в `DeliveryResult`, подавить `dueQuarter === plan.period`, скрыть `.delivery-composition` и пустые даты готовности на `draft`/в `Present`, выровнять `Запланировано` до старта квартала. |
| **8** | Разрыв Web UI ↔ API/CLI (критерии, веса, быстрые действия, полная форма КР) | Маршруты `planning_web.py:54–68` + `okr_web.py:64–128` есть (`criterion-weight`, `criterion-resolve`, `/api/plan/metric` с `shortLabel`), но в `gantt-okr-detail.js:70–104` и `gantt-okr-tracking.js:178–194` нет UI; `resultEditor` (`gantt-okr-forms.js:121–145`) усечён; нет аллокатора весов `Σ=100%` | Добавить полный UI управления критериями, модальные аллокаторы весов (КР цели и инициатив КР), быстрые действия в edit-режиме Report и единую форму `gantt-kr-form.js`. |
| **9** | `resolve_active_plan_id()` конфликтует при нескольких незакрытых планах | `planning/cycles.py:149–162` (`closed_metadata(plan) is None` считает `draft` активным), `planning_web.py:266–276` (`/api/plan/okr-options`) | В `resolve_active_plan_id()` учитывать только `status == "active"` с подсказкой `draft` ID при 0 активных; в `plan_list()` и `/api/plan/okr-options` поддержать `draft`. |
| **10** | `ops` и `ops undo` не покрывают OKR-мутации и `plan-close` | `vault/ops_undo.py:19` (`SUPPORTED_UNDO_COMMANDS = frozenset({"close_with_cascade", "draft.commit", "ops.undo"})`), `planning/cycles.py:88–146` | Интегрировать OKR-мутации и `plan.close` в `ops_recovery` и `SUPPORTED_UNDO_COMMANDS` (с защитой `plan.close` от зависимых пост-закрытых изменений). |
| **11** | `gantt-outcome` не принимает `--owner-confirmed`; многошаговый CLI | `interfaces/cli/plan_tree.py:35–62,106–127`, `planning/gantt_outcomes.py:61–152`, `okr/plan_outcomes.py:65–66,113–121` (требует `sources` при `actor == "ai"` даже при `ownerConfirmed == True`), `interfaces/cli/okr_cli.py:18–28` | Добавить `--owner-confirmed --reason` в `plan_tree.py` и `gantt_outcomes.py`; разрешить безисточниковую запись в `plan_outcomes.py` при `owner_confirmed=True` и `before.actor != "manual"`; расширить `okr-create`. |
| **12** | `result_transfer` не годится для квартального carryover | `planning/result_transfer.py:209–219` (требует разные открытые планы, изымает КР, требует `sources`) | Добавить мастер и команды `plan-carryover` (closed/active → новый `draft`, сохранение ID незавершённых задач, пропуск закрытых задач, чистые критерии). |

> **Примечание по путям MCP на `HEAD fe1ccca`:** схемы инструментов планирования и OKR расположены в `second_brain/interfaces/mcp/mcp_schemas/mcp_tools_planning.py` (`587` строк: `tool_plan_gantt`, `tool_task_manage`, `tool_okr_manage`, `tool_plan_read`, `tool_okr_read`), регистрация — в `tool_registry.py`, реализация обработчиков — в `mcp_planning.py`, `mcp_okr_tools.py`, `mcp_plan_report.py`, `mcp_planning_common.py`, `mcp_compact.py` и `mcp_plan_budgets.py`.

---

## §2. Жизненный цикл плана (`draft` → `active` → `closed`), период и `baselineComposition` (Блок 1 · P0)

### 2.1 Статусы плана, период и схема карточек `Plans/*.md`
1. **Канонические скаляры YAML-frontmatter `Plans/*.md` (`core/types.py`):**
   - `PLAN_PERIOD_FIELD = "period"` — формат `YYYY-Q[1-4]`, валидатор `validate_period()` в `work/records.py`.
   - `PLAN_STATUS_FIELD = "status"` — `"draft" | "active"` (опционально для legacy: если `status` отсутствует в YAML и нет `CYCLE_SEAL`, эффективный статус равен `"active"`).
   - Опционально `"start"` и `"end"` (`YYYY-MM-DD`, уточнение или нестандартные границы периода; `start <= end`).
2. **Порядок вычисления эффективного статуса в `PlanCards.plan_summary()` (`work/records.py:186–198`):**
   1. Если `closed_metadata(record) is not None` (`CYCLE_SEAL` / `closedSnapshot`) → `"closed"` (всегда побеждает независимо от YAML `status`).
   2. Иначе если в `record` (или state) задан `status == "draft"` → `"draft"`.
   3. Иначе → `"active"`.
3. **Защита целостности и `PlanStore.memberships`:**
   - В `core/types.py` определить `PLAN_SCALARS = (CYCLE_SEAL, PLAN_PERIOD_FIELD, PLAN_STATUS_FIELD, "start", "end")` и использовать его в `ALL_TYPES["plan"]` (`vault/lifecycle/common.py:43`), `locate_managed_card` (`vault/lifecycle/common.py:216`, где сейчас `TASK_SCALARS if kind == "task" else ()`), `_FIELDS["plan"]` (`vault/check_records.py:27`), `_CARD_FIELDS["plan"]` (`vault/state_sync.py:39`), `optional` в `vault/lifecycle/rename_move.py:302` и `Cycles.close` (`planning/cycles.py:131`, где сейчас `optional_scalars=(CYCLE_SEAL,)`), чтобы `vault check`, `state_sync`, `rename_move`, `locate_managed_card` и `Cycles.close` не отвергали и не теряли скаляры плана.
   - В `PlanStore.memberships()` (`work/records.py:231`) вызывать `self.plan_summary(path, record, None)` для открытых планов вместо `self.summary(path, record)`, чтобы `status`, `period`, `start`, `end` не терялись в `plan_list(..., include_counts=True)` и `okr_page()`.
4. **`plan-create` и совместимость `creation_hash` (`work/records.py:328–379`):**
   - `plan-create` принимает опциональные `--period YYYY-Q[1-4]`, `--start YYYY-MM-DD`, `--end YYYY-MM-DD`, `--status draft|active` (плюс `status` в `POST /api/plan/create` и `plan_gantt(action="create")`).
   - Когда `status` не передан (`None`), `prepare_create()` **не добавляет** `"status"` в `fields` до вычисления `creation_hash` (эффективный статус в `plan_summary` по умолчанию `"active"`), сохраняя полную побайтовую совместимость `requestId` / `creation_hash` существующих вызовов и тестов.
   - Web-мастер создания квартала (для будущего периода) и `plan-carryover` явно передают `status="draft"`.

### 2.2 Утверждение драфта (`plan-activate`), запрет закрытия `draft` и фиксация `baselineComposition`
1. **Точки входа `plan-activate`:**
   - CLI: `plan-activate <plan_id> --revision <rev> --request-id <key> [--as-of YYYY-MM-DD]`
   - HTTP: `POST /api/plan/activate` (`{id, revision, requestId, asOf?}`)
   - MCP: `plan_gantt(action="activate", plan_id=..., revision=..., request_id=..., as_of=...)`
2. **Предусловия:**
   - План обязан иметь эффективный статус `"draft"`, переданная `revision` должна совпадать с текущей ревизией плана (`ConflictError` при устаревшей ревизии; идемпотентность по `requestId` через `op_log`). При `status == "active"` без совпадающего `requestId` или при `status == "closed"` — `ConflictError`.
3. **Запрет `plan-close` на `draft` (`planning/cycles.py:62–146`):**
   - `Cycles.preview()`, `Cycles.close()` (и `close_preview` / `close_apply`) обязаны отклонять планы со статусом `"draft"` (`ConflictError` с подсказкой: сначала утвердить план через `plan-activate` либо удалить ненужный черновик через `plan-delete`).
4. **Атомарная транзакция активации (под `write_lock`, с записью в `op_log`):**
   1. Переключает `status` в `Plans/<plan>.md` на `"active"`.
   2. Записывает домен `baselineComposition` в `Settings/State/plans/<plan_id>.json` (`BUCKETS["plan"]`, `REVISION_KINDS`):
      ```json
      {
        "activatedAt": "2027-01-01",
        "objectives": {
          "<obj_id>": ["<kr_id_1>", "<kr_id_2>"]
        }
      }
      ```
5. **Инвариант `delivery_context()` (`planning/gantt_outcomes.py:39–58`):**
   - При `plan["status"] == "draft"`: `originalCount = activeCount`, `addedCount = 0`, `removedCount = 0`; строка диффа состава не формируется, `decisions` и `transfers` не шумят.
   - При `plan["status"] == "active"` и наличии `baselineComposition`:
     - для цели, присутствующей в `baselineComposition.objectives`: `originalCount = len(baseline_members)` — строго замороженный базовый снимок на момент `plan-activate` (не смешивается с КР, добавленными позже); `removedCount = len(baseline_members - active_members)`, `addedCount = len(active_members - baseline_members)`;
     - для цели, добавленной *после* активации (отсутствует в `baselineComposition.objectives`): `originalCount = 0`, `addedCount = len(active_members)`.
   - При `plan["status"] == "active"` без `baselineComposition` (legacy-планы `OKR Q4 2023 – Q4 2026`): сохраняется текущее поведение (`len(members | former)`).

### 2.3 Выборки планов и `resolve_active_plan_id()`
1. **`resolve_active_plan_id()` (`planning/cycles.py:149–162`):**
   - Выбирает исключительно планы со статусом `"active"` (игнорирует как `"closed"`, так и `"draft"`).
   - Если активных планов `0`, но в хранилище есть `draft`-планы, ошибка явно перечисляет найденные черновики (`id (title)`) и подсказывает передать `plan_id` либо активировать один из них (`plan-activate`).
2. **`plan_list()` (`planning/plan_view.py:15–32`) и MCP `_plan_list_options()` (`mcp_schemas/mcp_tools_planning.py:10–17`):**
   - Поддерживает `status in (None, "draft", "active", "closed")`; без фильтра возвращает все неархивные планы, с явным `status` фильтрует строго по эффективному статусу; `include_counts=True` сохраняет точный `status` и `period`.
   - В `mcp_schemas/mcp_tools_planning.py:12` расширить `status.enum` до `["draft", "active", "closed"]`.
3. **`/api/plan/okr-options` (`planning_web.py:252–277`) и `gantt-scope.js`:**
   - Включает в `plans[]` и `active`, и `draft` планы (с явным полем `status` и `period`), а в `objectives[]` — цели как активных, так и черновых планов, чтобы Web UI (`gantt-scope.js`, `assignmentEditor`, единая форма КР) полноценно работал с черновиками.
4. **`KeyResults.active_board` / `board` (`okr/okr.py`):**
   - Явное указание `plan_id` открывает любой существующий план (`draft`, `active`, `closed` в read-only); автовыбор без `plan_id` использует `resolve_active_plan_id()`.

### 2.4 Метаданные периода (`period`, `start`, `end`) без парсинга заголовка
1. **Backend:** `plan_day()` (`planning/delivery_projection.py:45–56`) уже читает `period` (расширить при наличии явных `start`/`end`: `min(max(today, start), end)`). Добавить проброс `period`, `status`, `start`, `end` в `delivery_report` (`delivery_projection.py:176–190`) и `Gantt.view` (`planning/gantt.py:103` — через `**plan` и явное включение в `DeliveryReportContent` / `GanttReportData`).
2. **Frontend (`web/gantt/gantt-axis.js:335–347`, `web/gantt/gantt-toolbar.js:66–73,297`, `web/gantt/gantt-okr-forms.js:30–36`):**
   - Вынести хелпер `planQuarter(plan)`: приоритетно читает `plan.period` (`YYYY-Q[1-4]`) и `plan.start`/`plan.end`, и только при их отсутствии (legacy-планы) падает на `namedQuarter(plan.title)`.
   - `okrHeading` и `futureReportStart(plan, today)` в `gantt-toolbar.js` переводятся на `planQuarter(plan)`.
   - В `planEditor` (`gantt-okr-forms.js:30–36`) добавить поля `period` (`YYYY-Q[1-4]`) и `status` (`draft | active`, при создании будущего квартала по умолчанию `draft`).

---

## §3. Типы КР (`krKind`), визуальная система и правила доступности

### 3.1 Сравнительная таблица трёх типов КР
| Параметр | 1. Ежемесячная метрика (`monthly_metric`) | 2. Квартальная метрика (`quarterly_metric`) | 3. Проектный КР (`deadline`) |
|---|---|---|---|
| **Смысл и зачёт** | Регулярное обязательство, проверяемое в каждом месяце квартала по 1–3 числовым критериям | Измеримый порог, достигаемый в пределах квартала (по последнему валидному замеру квартала) | Конкретная поставка/результат к согласованному сроку |
| **Критерии по умолчанию** | 1–3 числовых критерия (`period="month"`, `mode="every"`) | 1–3 числовых критерия (`period="quarter"` или `"point"`, `mode="once"`) | Без критериев по умолчанию; доп. метрики под `<details>Дополнительно</details>` |
| **Полоса в «Отчёте» (`layoutBand`)** | `"monthly_metrics"` — полноширинная полоса **над** `quarterly_metrics` и `month_grid`, 3 ячейки строго под `Январь \| Февраль \| Март` | `"quarterly_metrics"` — полноширинная карточка **над** `month_grid` (под `monthly_metrics`) с прогресс-баром `факт / цель` и строкой `trend[]` | `"month_grid"` — карточка в колонке своего `deliveryMonth`; без срока — `"unscheduled"` («Требуется определить срок») |
| **Срок сдачи (`due` / `deliveryMonth`)** | Запрещён для размещения; никогда не попадает в `unscheduled` | Запрещён для размещения (ориентир — квартал плана); никогда не попадает в `unscheduled` | Обязателен (`due` / `dueMonth` / `dueQuarter` / `proposedMonth`); единственный тип, попадающий в `unscheduled` |
| **Цветовая тема и граница** | **Teal (изумрудно-бирюзовый):** левая полоса `4px`, лёгкая мятная тонировка шапки | **Royal Indigo (королевский индиго, отличный от `--milestone` Цели):** левая полоса `4px`, лёгкая сине-индиго тонировка шапки | **Slate Blue (нейтрально-синий):** нейтральная карточка, левая полоса `3px` |
| **Пиктограмма (SVG) + бейдж** | Иконка `pulse` (волна/пульс) + бейдж `Ежемесячная метрика` + вес КР `%` | Иконка `target` (мишень) + бейдж `Метрика квартала` + вес КР `%` | Иконка `calendar` (календарь/флаг) + бейдж `Проект` + вес КР `%` + `Начало · Срок` |

### 3.2 Классификация КР в `outcomeHistory` и детерминированный резолвер `effective_kr_kind()`
1. **Канонические значения `krKind` / `mode`:**
   - Канонический тип КР: `"deadline" | "monthly_metric" | "quarterly_metric"`.
   - Поле в событии `outcomeHistory["result/<id>"][]`: `mode` расширяется до `"deadline" | "monthly_metric" | "quarterly_metric" | "metric"` (`"metric"` — алиас обратной совместимости для чтения исторических записей и старых клиентов). В API/проекции отдаётся вычисляемое поле `krKind`.
   - Для `"objective/<id>"` в `outcomeHistory` допустимы только `"deadline"` (и legacy `"metric"` при чтении, который больше не переопределяет расчёт Цели в `okr_readiness.py`).
2. **Детерминированный резолвер `effective_kr_kind(outcome, criteria, kr)`:**
   - Если `outcome` задан и `outcome.get("mode") in ("monthly_metric", "quarterly_metric", "deadline")` → вернуть `outcome["mode"]`.
   - Если `outcome` задан и `outcome.get("mode") == "metric"` (legacy-алиас):
     - если среди активных (не `cancelled`) критериев КР есть хотя бы один с `period == "month"` и `mode == "every"` → вернуть `"monthly_metric"`;
     - иначе → вернуть `"quarterly_metric"`.
   - Если `outcome` отсутствует (`None` / пустой в legacy-плане):
     - если среди активных критериев есть `period == "month"` и `mode == "every"` → вернуть `"monthly_metric"`;
     - иначе если у КР в frontmatter задан `unit` ИЛИ есть хотя бы один активный числовой критерий (и нет `due`/`dueMonth`) → вернуть `"quarterly_metric"`;
     - иначе → вернуть `"deadline"`.
3. **Инварианты валидации в `second_brain/okr/plan_outcomes.py`:**
   - В `_FIELDS` и `outcome_events()` разрешить `mode in ("deadline", "monthly_metric", "quarterly_metric", "metric")` для `result/*`.
   - Когда `mode in ("monthly_metric", "quarterly_metric", "metric")`:
     - запрещены `completed` и `confirmedOnTime` (`ValueError`);
     - для новых записей (`monthly_metric` / `quarterly_metric`) запрещено передавать `due`, `dueMonth`, `proposedMonth` (кроме чтения старых записей с `mode == "metric"`).
   - **Обязательное правило перехода `deadline → monthly_metric | quarterly_metric` (`gantt_outcomes.set_outcome`):**
     - `plan_outcomes.py:95–97` и `gantt_outcomes.py:112–113` сохраняют `before["dueMonth"]`, если явно не передан `clear_deadline=True`, и требуют непустой `reason` при изменении `commitment(before) != commitment(event)`.
     - При смене `mode` с `"deadline"` на `"monthly_metric"` или `"quarterly_metric"` сервер/CLI/UI **обязаны** передавать `clear_deadline=True` (`clearDeadline=true`) и непустой `reason`. Перевод без `clearDeadline=True` при наличии прежнего срока возвращает ошибку валидации.

### 3.3 Архитектура CSS-токенов (`second_brain/web/tokens.css`)
Чтобы исключить визуальное смешение `quarterly_metric` с шапкой Цели (`--milestone: #7253b3` / `--milestone-bg: #f1ecfc` / `--milestone-border: #d6c5f7`, `tokens.css:44–46`), для `quarterly_metric` применяется холодный **королевский индиго** (`230–235°` против `260°` у `--milestone`).

Все новые токены объявляются **только** в `second_brain/web/tokens.css` (raw hex-цвета в остальных CSS-файлах запрещены; каждый токен должен использоваться хотя бы в одном правиле; dark-theme правила строго scoped в `@media screen { :root[data-resolved-theme="dark"] { ... } }`):

```css
/* В :root (светлая тема) */
--kr-monthly-accent: #0f766e;
--kr-monthly-bg: #effaf7;
--kr-monthly-border: #9ad8cc;
--kr-monthly-badge-bg: #dbf3ec;
--kr-monthly-badge-ink: #0c5953;

--kr-quarterly-accent: #3746b3;
--kr-quarterly-bg: #eff2fc;
--kr-quarterly-border: #b6c2f2;
--kr-quarterly-badge-bg: #e1e6fa;
--kr-quarterly-badge-ink: #273491;

--kr-deadline-accent: #47627d;
--kr-deadline-bg: #f6f8fa;
--kr-deadline-border: #cbd5e1;
--kr-deadline-badge-bg: #e9eff5;
--kr-deadline-badge-ink: #31465c;

/* В @media screen { :root[data-resolved-theme="dark"] { ... } } */
--kr-monthly-accent: #4fd1c5;
--kr-monthly-bg: #172a28;
--kr-monthly-border: #2a5550;
--kr-monthly-badge-bg: #1d3936;
--kr-monthly-badge-ink: #9ae6de;

--kr-quarterly-accent: #8fa0ff;
--kr-quarterly-bg: #1c2038;
--kr-quarterly-border: #3a4478;
--kr-quarterly-badge-bg: #252b4d;
--kr-quarterly-badge-ink: #c5ceff;

--kr-deadline-accent: #8da9c4;
--kr-deadline-bg: #1e252c;
--kr-deadline-border: #394652;
--kr-deadline-badge-bg: #26303a;
--kr-deadline-badge-ink: #c4d4e3;

/* В @media print { :root { ... } } */
--kr-monthly-accent: #0f5f58;
--kr-monthly-bg: #f2f9f7;
--kr-monthly-border: #87bdb2;
--kr-monthly-badge-bg: #e5f3ef;
--kr-monthly-badge-ink: #0c4b45;

--kr-quarterly-accent: #2d3a99;
--kr-quarterly-bg: #f2f4fc;
--kr-quarterly-border: #9daae0;
--kr-quarterly-badge-bg: #e6eafa;
--kr-quarterly-badge-ink: #222c75;

--kr-deadline-accent: #3d5266;
--kr-deadline-bg: #f7f9fb;
--kr-deadline-border: #b8c4d0;
--kr-deadline-badge-bg: #edf1f5;
--kr-deadline-badge-ink: #2b3b4a;
```

### 3.4 Доступность (WCAG 1.4.1, скринридеры, проектор, печать)
1. **Запрет кодирования только цветом или только эмодзи:** статус каждого месяца/критерия передаётся комбинацией SVG-пиктограммы из `shared/icons.js`, стилевого тона и текстовой/доступной метки (`aria-label` и видимый компактный чип/текст, без голых эмодзи `✅` / `🔴`).
2. **Таблица канонических статус-меток:**

| Код состояния (`state` / `status`) | SVG-иконка (`shared/icons.js`) | Видимый текст / суффикс | `aria-label` | Токен цвета |
|---|---|---|---|---|
| `met` | `check` (галочка) | `Выполнено` (или чип-иконка + `aria-label` в узких ячейках) | `Порог выполнен` | `--ok` / `--ok-bg` / `--ok-border` |
| `missed` | `x` / `alert` | `Ниже порога` | `Порог не выполнен` | `--danger` / `--danger-bg` / `--danger-border` |
| `missing` | `alert` | `Нет замера` | `Закрытый месяц без замера` | `--danger` / `--danger-bg` / `--danger-border` |
| `interim` | `clock` | `Идёт · предварительно` | `Текущий месяц, предварительный замер` | `--warn` / `--warn-bg` / `--warn-border` |
| `future` | `calendar` | `Запланировано` | `Будущий период, ожидается замер` | `--muted` / `--surface-subtle` |
| `unavailable` | `lock` / `alert` | `Нет доступа` | `Источник замера недоступен` | `--warn` / `--warn-bg` |
| `stale` / `incompatible` / `noBase` | `alert` | `Устарело` / `Несопоставимо` / `Нет базы` | Соответствующее пояснение | `--warn` / `--warn-bg` |

3. **Контрастность и печать:** все бейджи типов (`.kr-type-badge`) и статусы имеют контраст текста к фону не ниже `4.5:1` в светлой и тёмной темах; в `@media print` цветные заливки поддерживаются рамками `border-left: 4px solid var(--kr-*-accent)`.
4. **Статические имена классов в JS/CSS:** использовать полные литеральные классы `.kr-kind-monthly_metric`, `.kr-kind-quarterly_metric`, `.kr-kind-deadline` без динамической склейки строк (`findDeadCssClasses` в `tests/frontend-architecture.test.mjs`).

---

## §4. Модель критериев, замеров, весов и математика `okr-progress`

### 4.1 Расширения критериев в `criteriaEvents` (`Settings/State/key_results/<kr_id>.json`)
Реализуются в `okr_criteria.py`, `okr_criteria_events.py`, `metric_periods.py`, `okr_core.py` (с выносом чистых helper-ов в `okr/monthly_metrics.py` и `okr/okr_evidence.py`):

1. **`monthlyTargets: dict[str, str]` (опциональный словарь помесячных порогов):**
   - Ключи: строка `"YYYY-MM"` (`_MONTH_RE`: `(?!0000)[0-9]{4}-(?:0[1-9]|1[0-2])`).
   - Значения: десятичная числовая строка, прошедшая `parse_number(val)` (если `ratio=True`, дополнительно `0 <= Decimal(val) <= 100`).
   - Допустимо **только** при `kind == "numeric"` и `period == "month"` (для `boolean`, `point`, `quarter`, `test`, `check` — `ValueError`).
   - В `criteriaEvents`: сохраняется в `"event": "define"` (если не пусто) и в `"event": "target"` вместе с `fromMonthlyTargets` (для исторического `definition_at(metric, cutoff)`).
   - **Резолв эффективного порога:** `effective_target = (definition.get("monthlyTargets") or {}).get(window, definition.get("target"))`. В `observation_fields()` (`metric_periods.py:38–44`), `replay_event()` (`okr_criteria_events.py:251–258`) и `read_ledger()` (`okr_core.py:477–499`) проверка `obs["target"] == effective_target` обязана использовать `effective_target` для `window` наблюдения.
   - **Идемпотентность `requestHash`:** включать отсортированный `monthlyTargets` в `params` (`okr_criteria.py:168`) **только** когда словарь не пуст.
   - **CLI `okr-criterion-target`:** `--month-target YYYY-MM=VALUE` (повторяемый), `--clear-month-targets` (взаимоисключающий); если оба флага не переданы, существующие `monthlyTargets` сохраняются.

2. **`proportional: bool = False` (опциональный флаг пропорционального зачёта):**
   - Допустим **только** при `kind == "numeric"` (при `boolean` — `ValueError`); пропорциональная шкала валидируется как линейная (`operator == ">="` при `target > 0` или `target > baseline`, либо `operator == "<="` при `baseline > target`; иначе — `ValueError`).
   - Защитное правило на исторических данных: если при `proportional=True` и `met is False` вызов `_factual_progress()` вернул `None` (например, без `baseline` при `<=`), балл критерия принимается равным **`0`** (никогда не `None`).
   - Сохраняется в `"event": "define"` (при `True`) и `"event": "target"` (с `fromProportional`); в `requestHash` включается только при `proportional is True`.
   - CLI: `--proportional` / `--no-proportional` на `okr-criterion-add` и `okr-criterion-target`; на `okr-criterion-add` (`okr_cli.py:93–106`) также добавить недостающий флаг `--weight`.

3. **Переименование и удаление критерия (`okr-criterion-rename`, `okr-criterion-delete`, Блок 2 · P0):**
   - Новые типы событий в `okr/okr_criteria_events.py` (`replay_event`):
     - `{"event": "rename", "id": cid, "fromTitle": old, "title": new, "shortLabel"?: ..., "changedAt": ..., "actor": ...}` — сохраняет `criterionId`, все `baselines`, `measurements`, `resolutions`, `metricBindings`, меняет отображаемое название (`title` и опционально `shortLabel`).
     - `{"event": "delete", "id": cid, "changedAt": ..., "actor": ...}` — **разрешено только если по критерию отсутствуют:** (a) фактические измерения в `measurements` / `read_ledger`, (b) `baseline`, (c) `resolution` (`measured` / `accepted_by_stakeholder` / `cancelled`). При наличии хотя бы одного из них — **строгий отказ (`ConflictError`)** с подсказкой использовать `okr-criterion-resolve --resolution cancelled`.
     - При удалении чистого критерия: помечает критерий удалённым при реплее `criteriaEvents`, удаляет привязки этого `criterionId` из `metricBindings` во всех незакрытых планах (чтобы `check_records` и `gantt_metrics` не оставляли dangling criterion) и обновляет веса оставшихся критериев.
     - **Особый случай `primary=True`:** `gantt_metrics.py:123` записывает `metricBindings[].criterionId = "primary"`, когда `criterion.get("primary")` истинно, а YAML-поля `unit`/`target` на карточке КР вызывают синтез «призрачного» `"primary"` критерия (`result_readiness.py:23`, `okr_criteria_summary.py:192`, `gantt_metrics.py:19`, `effective_kr_kind()`). Поэтому при удалении чистого `primary=True` критерия (с `0` измерений) транзакция обязана также удалить запись с `criterionId == "primary"` из `metricBindings` и очистить YAML `unit`/`target` на карточке `Plans/OKR/<KR>.md`.
   - CLI: `okr-criterion-rename <kr_id> <criterion_id> --title "..." [--short-label "..."] --revision REV`, `okr-criterion-delete <kr_id> <criterion_id> --revision REV [--preview] [--token <token>]`.
   - HTTP: `POST /api/plan/okr/criterion-rename`, `POST /api/plan/okr/criterion-delete`.
   - MCP: `okr_manage(action="criterion_rename" | "criterion_delete", ...)`.

### 4.2 Расширения замеров (`measurements` и `criteriaEvents`)
1. **`displayNote: str | None`:**
   - Опциональная однострочная подпись контекста к замеру (до `60` символов после `.strip()`, пустая строка нормализуется в `None`; запрещены `\r`, `\n`, `\0`, `ord(c) < 32`, `<!--`, `[[`, `]]`).
   - Допустимо как для обычных числовых (`value`), так и для долевых (`ratio=True`: `numerator` + `denominator`) замеров.
   - **Сквозная передача для primary-критериев:** добавить `display_note: str | None = None` в `ResultService.measure` (`okr/contracts.py`), `KeyResults.measure()` (`okr.py:506`) и делегирующий вызов в `okr_criteria.observe_criterion()` (`okr_criteria.py:212–213`).
   - **Критично (`okr_core.py:535–537`):** включить `"displayNote"` в кортеж сравнения `observation_replayed()`, чтобы повторная отправка того же числа в тот же день с новым `displayNote` не игнорировалась.
   - **Приватность (`protect_evidence_text`, `okr_core.py:286–308`):** при `source.unavailable === true` `"displayNote"` затирается наравне с текстом основания.
2. **Обязательность `source`:** каждое фактическое измерение критерия по-прежнему требует проверенный `source` (`{path, line, quote?, literal_span?}`) и проходит `check_quote` и `require_shared_sources`.

### 4.3 Пакетное управление весами (`okr-weights`) и бейдж веса КР
1. **Пакетная команда `okr-weights` (Блок 5 · P2 + Web Аллокатор Блок 4 · P1):**
   - CLI: `okr-weights --scope objective|key_result --owner <obj_id|kr_id> --weights-json <json|-> [--allow-partial] [--preview] [--token <token>]`
   - HTTP: `POST /api/plan/okr/weights` (`{scope, ownerId, items: [{id, weight}], allowPartial?, preview?, token?, revision?}`)
   - MCP: `okr_manage(action="set_weights", ...)`
   - Правила валидации и транзакции:
     - проверяет неотрицательность весов (`0 <= w <= 1`, либо ввод в UI `0..100%` переводится в `0..1` десятичной строкой), принадлежность всех ID одному владельцу;
     - по умолчанию (и всегда в UI-аллокаторе) требует строгий инвариант суммы **$\sum w_i = 1.0$** (`100%`, допуск `1e-6` при нормализации; при `--allow-partial` допускает неполное распределение в черновике с суммой $\le 1.0$);
     - атомарно обновляет `weights` state под `write_lock` и пишет одну запись в `op_log` (откат за один `ops undo`).
2. **Вес КР в `Gantt.view` и `DeliveryResult`:**
   - В `planning/gantt.py:85` добавить `"krKind"` и `"weight"` в `fields` результатов.
   - В `DeliveryResult` (`delivery_types.py`, `delivery_projection.py:134–141`, `gantt_report_cli.py:_small_row`) добавить `weight: str | float | None`.

### 4.4 Наблюдаемые метрики Цели (`metricBindings`, `owner="objective"`, `weight=0`)
- В `metric_bindings.py` при `owner == "objective"` `weight` всегда трактуется как `0`.
- `okr.py:151` (`active_board`) загружает `metric_bindings(self.root, plan_id)` безусловно.
- `result_readiness.py:12–27` (`owned_criteria`) возвращает `(own, delegated)` так, чтобы критерий с `owner == "objective"` **оставался** в `own` (для расчёта своего КР) и одновременно попадал в `delegated` (для проекции в `goal["metrics"]`).
- `okr_readiness.py:605` **не вызывает** `apply_result_readiness(goal, goal_metrics, "results")`: прогресс Цели всегда равен взвешенной сумме активных КР Цели.

### 4.5 Математическая модель и граничные случаи `okr-progress`
Модули: `second_brain/okr/okr_readiness.py`, `result_readiness.py`, `okr_criteria_summary.py`, `metric_periods.py`, `metric_progress.py`, `okr/monthly_metrics.py`.

1. **Дата отсечки (`as_of` и `cutoff`):**
   - Живой вызов `okr-progress` по умолчанию использует `as_of = date.today().isoformat()`.
   - `--as-of YYYY-MM-DD` / `as_of` пробрасывается в `KeyResults.board()`, `KeyResults.active_board()`, `okr_criteria_summary.summarize()`, `okr_core.latest_observation()`, `effective_history()` и в `GanttReport._draft` (`gantt_report.py:406`: `self.gantt.view(identifier, raw_metrics=True, as_of=day)`).
   - Единое правило отсечки:
     $$\text{cutoff} = \min(\text{as\_of},\ \text{today})$$
     Фактические наблюдения после `cutoff` игнорируются на всех уровнях расчёта; будущие относительно `cutoff` месяцы не закрыты.

2. **Отключение `workEstimate`-фоллбэка на метрических КР (`okr_readiness.py:591`, `result_readiness.py:46–50`):**
   - Классификация КР определяется через `effective_kr_kind(outcome, own_criteria, kr)` (без короткого выхода при отсутствии `outcome` или из-за `proposalOnly`).
   - Для любого КР с `effective_kr_kind(...) in ("monthly_metric", "quarterly_metric")`: если итоговый метрический процент `value is None`, `apply_result_readiness()` **запрещено** подставлять `workProgress` в `progress["value"]`. Вместо этого:
     - `progress["childValue"] = progress["value"]`, `progress["childHasEstimates"] = progress["hasEstimates"]`;
     - `progress["value"] = None`, `progress["status"] = "incomplete"`, `progress["hasEstimates"] = False`;
     - `progress["readinessBasis"] = "monthlyMetricPlanned"` (при `k == 0`) или `"metricPlanned"` (для `quarterly_metric` без замеров / при `unavailable`).

3. **Формулы по типам КР:**
   - **Проектный КР (`deadline`):** без изменений — если `outcome.completed` или `outcome.confirmedOnTime is True` → `progress.value = "100"`, `readinessBasis = "delivery"`, `hasEstimates = False`; иначе взвешенная готовность активных задач (`readinessBasis = "work"`, при `workProgress == "100"` выставляется `awaitingAcceptance = True`).
   - **Квартальная метрика (`quarterly_metric`):** по активным (не `cancelled`) критериям на `cutoff`:
     - `accepted_by_stakeholder` (с источником и датой `<= cutoff`) → `score = 100`;
     - `source.unavailable` → `score = None` (`unavailable`);
     - замер валиден и `met is True` → `score = 100`;
     - замер валиден и `met is False`: `0` (при `proportional == False`) либо `factualProgress` `0..100` по `_factual_progress` (`okr_criteria_summary.py:51–92` от `Decimal(obs["value"])`; при возврате `None` → `0`);
     - `missing` / `stale` / `incompatible` / `noBase` → `score = None`.
     - Итог КР через `metric_progress()`: взвешенная сумма активных положительно-взвешенных критериев; если хотя бы у одного из них `score is None`, `progress.value = None` (`readinessBasis = "metricPlanned"`), иначе `readinessBasis = "metric"`, `hasEstimates = False`.
   - **Ежемесячная метрика (`monthly_metric`):** для 3 месяцев квартала `[M1, M2, M3]`:
     - **Классификация месяца `M` относительно `cutoff`:**
       - `M > cutoff[:7]` → `state = "future"`, `monthScore = None`.
       - `M == cutoff[:7]` и `cutoff < _period_end("month", M)` → `state = "interim"` (или `unavailable` / `stale` / `incompatible` / `noBase`), `met = None`, `monthScore = None` (не входит в `closed` и `S(M)`).
       - `M < cutoff[:7]` или (`M == cutoff[:7]` и `cutoff >= _period_end("month", M)`) → **закрытый месяц**:
         1. Участвуют только критерии, определённые на дату `<= end(M)` (`definition_at(c, end_M)`) и не отменённые (`cancelled`) на дату `<= end(M)`.
         2. Порог месяца: `target_M = definition_at(c, end_M).get("monthlyTargets", {}).get(M, definition.get("target"))`.
         3. Если по `resolutionHistory` на конец `M` действует `accepted_by_stakeholder` для месяца `res_date[:7] == M` (действует строго на один месяц `M`): при `source.unavailable` → `c_score(M) = None`, иначе при верифицированном источнике → `c_score(M) = 100`, `met = True`.
         4. Иначе при `source.unavailable` → `c_score(M) = None`; при валидном замере (`<= min(cutoff, end_M)`) `met = meets_target({**c, **definition, "target": target_M}, obs)` → `100` если `met`, иначе `0` (или `factualProgress` при `proportional=True`, `0` при `None`); при `missing`/`stale`/`incompatible`/`noBase` → `c_score(M) = 0`, `met = False`.
         5. Если у любого активного положительно-взвешенного критерия `c_score(M) is None` → `S(M) = None`, `month.state = "unavailable"`, `needsReview = True`. Иначе `S(M)` = взвешенное среднее `c_score(M)` в месяце `M`; `month.state`: `"met"` (все активные `met is True`, `S(M) == 100`), `"missing"`/`"stale"`/`"incompatible"`/`"noBase"` (если все без валидного замера), иначе `"missed"`.
     - **Квартальный итог по закрытым месяцам `closed` (`k = len(closed)`):**
       - `closedMonths = {"met": count(M.state == "met"), "totalClosed": k, "totalQuarter": 3}` (в UI: `N из 3 мес.`).
       - При `k == 0` или при наличии `M ∈ closed` с `S(M) is None` (`unavailable`): `progress.value = None`, `progress.status = "incomplete"`, `progress.readinessBasis = "monthlyMetricPlanned"`, `progress.hasEstimates = False`.
       - При `k ∈ {1, 2, 3}` и всех непустых `S(M)`:
         $$\text{progress.value} = \frac{\sum_{M \in \text{closed}} S(M)}{k}$$
         (точная `Decimal`-арифметика с `rounded_progress(..., recurring=True)` из `metric_progress.py:15–24`). При `k < 3`: `progress.status = "complete"`, `hasEstimates = True`, `readinessBasis = "monthlyMetricInterim"`. При `k == 3`: `progress.status = "complete"`, `hasEstimates = False`, `readinessBasis = "metric"`.
4. **Свёртка на уровень Цели (`goal_progress`) и Плана (`mean_progress`):**
   - Строгое правило полноты (`okr_readiness.py:450`): если хотя бы один КР Цели с `weight > 0` имеет `progress["value"] is None`, то `goal["progress"]["value"] = None` (с перечислением в `missingValues`); как только для всех `weight > 0` КР `value` непустой (для `monthly_metric` начиная с `k >= 1`), `goal_progress()` возвращает точную взвешенную сумму.

---

## §5. Порядок элементов (`planOrder`), `krKind`-полосы и синхронизация имён файлов (Блок 3 · P1)

### 5.1 Хранение порядка в состоянии плана (`Settings/State/plans/<plan_id>.json`)
1. Добавить домен `planOrder` в `BUCKETS["plan"]` (`core/state_store.py`):
   ```json
   {
     "objectiveOrder": ["obj_1", "obj_2"],
     "resultOrder": {
       "obj_1": ["kr_a", "kr_b", "kr_c"]
     }
   }
   ```
2. Отвязка от имени `.md`-файла (исключает обходные префиксы вроде `КР 1.0а`, `КР 3.0а`).
3. **Правила слияния и обратной совместимости:**
   - Если `planOrder` отсутствует (legacy-планы) — сохраняется прежний порядок чтения из `iter_objectives()` (`okr/okr_core.py:556`) / `iter_key_results()` (`okr/okr_core.py:576` → `core/storage.py:265–266`), т.е. вывод исторических планов `OKR Q4 2023 – OKR Q4 2026` не меняется ни на байт.
   - Элементы из `objectiveOrder` / `resultOrder[obj_id]` идут в заданном порядке; несуществующие/удалённые ID игнорируются; новые ID, не вошедшие в `planOrder`, детерминированно дописываются в хвост (по порядку создания/пути).

### 5.2 Разрешение Пересечения 2: `resultOrder` внутри каждой `krKind`-полосы
1. В `okr.board`, `work/plan_tree_core.py:150,200` (`plan_outline`), `planning.delivery_projection.delivery_report`, `web/gantt/gantt-tree.js` (`treeRows`/`chartRows`) и `web/gantt/delivery-report.js`:
   - Цели (`objectives[]`) сортируются по `planOrder.objectiveOrder`.
   - Внутри каждой цели КР сначала группируются по каноническим полосам `krKind` в порядке:
     1. `monthly_metric`
     2. `quarterly_metric`
     3. `deadline`
   - **Внутри каждой `krKind`-полосы** КР сортируются по `planOrder.resultOrder[objectiveId]`.
   - **Учёт планов без инициатив (`gantt-tree.js:117–118`):** `chartRows()` делает ранний `return rows` (`treeRows(...)`) при `!index.enabled`, поэтому сортировка по `(krKind band, resultOrder)` обязана выполняться уже в `okr.board` / `plan_outline` (и при необходимости в `treeRows()` до ветки `!index.enabled`), чтобы планы и цели без задач также отображались в порядке `planOrder`.
2. **Переключатель сортировки в Отчёте (`Помесячный отчёт`):**
   - По умолчанию используется `orderMode = "plan"` (`resultOrder` внутри полосы/секции).
   - В `.period-tools` (скрыто в `body.gantt-present`) доступен опциональный переключатель `Порядок плана | По сроку (due)` для оперативного просмотра дедлайнов без мутации `planOrder`.

### 5.3 Команда и UI изменения порядка (`okr-order`)
- CLI: `okr-order <plan_id> (--objectives ID1,ID2,... | --objective <obj_id> --results KR1,KR2,...)` (поддержка и списка через запятую, и пробельных аргументов).
- HTTP: `POST /api/plan/okr/order` (`{planId, objectiveOrder? | {objectiveId, resultOrder}, revision?}`).
- MCP: `okr_manage(action="reorder", ...)`.
- Web UI: кнопки перемещения вверх/вниз (`↑` / `↓` + keyboard `Alt+Up` / `Alt+Down` для доступности) на карточках целей/КР на доске OKR и в edit-режиме Отчёта; немедленное сохранение с проверкой `revision`.
- Запрещено на `status == "closed"` (`ConflictError`).

### 5.4 Опциональная синхронизация имени `.md`-файла (`--sync-filename`)
- Флаг `--sync-filename` на `okr-rename` (для `Plans/OKR/*.md` в `status == "draft"`) и на `plan-rename` (в `draft`/`active`), плюс поддержка `Plans/OKR/*.md` и `Plans/*.md` в `record-rename` через `vault/lifecycle/rename_move.py`:
  - формирует безопасное имя файла от нового `title` (обезвреживание `/`, `:`, коллизий суффиксом ID);
  - переименовывает `.md`-файл и атомарно обновляет все wikilinks/markdown-ссылки и state-пути (`_collect_markdown_link_rewrites` + `_collect_state_path_rewrites`) с прохождением `vault check --links`.
- Для `active`-планов `okr-rename` без явного `--sync-filename` имя `.md`-файла не меняет, чтобы не ломать внешние ссылки в ходе квартала.

---

## §6. CRUD, рефакторинг OKR-дерева, `ops` / `ops undo` и перенос квартала (Блоки 2 & 5 · P0, P2)

### 6.1 Удаление / архивирование карточек OKR (`key_result`, `objective`, `plan`)
Все деструктивные/структурные операции поддерживают 2-шаговый контракт подтверждения **`--preview` → `--token` (CLI) / `previewToken` / `cascade_revision` (HTTP/MCP)** и возвращают точный список затронутых файлов, пересчитанных весов и сохранённых общих задач.

1. **Точки входа:**
   - CLI: расширение `record-delete` / `record-archive` (`vault/lifecycle/`) и алиасы `okr-delete <kr_or_obj_id>`, `plan-delete <plan_id>`.
   - HTTP: `POST /api/plan/okr/delete`, `POST /api/plan/delete`.
   - MCP: `okr_manage(action="delete")`, `plan_gantt(action="delete")`.
2. **Правила по типам карточек (`vault/lifecycle/okr_lifecycle.py` + `common.py`, `archive_delete.py`, `references.py`, `gantt_links.py`):**
   - **`key_result`:**
     - Разрешено в `status == "draft"` или для standalone КР вне плана.
     - В `status == "active"` разрешено **только** при отсутствии замеров в `measurements`/`criteriaEvents`, отсутствии записей в `outcomeHistory`, `resultTransfers`, `ganttReports` и `cycle_snapshots`. При наличии истории — отказ (`ConflictError`) с подсказкой использовать `plan-scope --exclude` или `okr-criterion-resolve --resolution cancelled`.
     - **Инвариант общих сущностей:** карточки `Tasks/*.md` и `Projects/*.md` **НЕ удаляются и НЕ архивируются**. Убираются только ссылки в теле КР, записи веса в state, вхождения в `metricBindings`, `planOrder.resultOrder`, черновые привязки в `draft`. В `preview` явно перечисляются задачи, которые останутся в `Tasks/` и выйдут из состава плана (если не привязаны к другому КР/прямо в плане).
     - Удалённый в `draft` КР не попадает в `baselineComposition` / `originalCount`.
   - **`objective`:**
     - В `draft` или `active`: разрешено при 0 КР и 0 истории в отчётах/снимках.
     - Непустая цель (с КР): разрешена **только** в `draft` с явным выбором режима в `--preview`: `cascade_results=True` (каскадное удаление черновых КР без истории с сохранением задач) либо `reassign_to=<target_objective_id>`. В `active` удаление непустой цели запрещено.
   - **`plan`:**
     - Разрешено (delete или archive) **только** для `status == "draft"` (без снимков и `CYCLE_SEAL`) или пустого незакрытого плана без `CYCLE_SEAL` и сохранённых снимков. Закрытые (`closed`) и активные планы с историей защищены.
   - В `find_references()` и `plan_reference_reasons()` добавляется поддержка `Plans/` и `Plans/OKR/`, гарантирующая `0` битых ссылок в `vault check --links`.

### 6.2 Перенос КР между целями в одном плане (`okr-move`)
- CLI: `okr-move <kr_id> --to-objective <obj_id> [--allow-direction-change] [--plan <plan_id>] [--index N] [--preview] [--token <token>]`
- HTTP: `POST /api/plan/okr/move` (`{planId, resultId, targetObjectiveId, allowDirectionChange?, index?, preview?, token?, revision?}`)
- MCP: `okr_manage(action="move_kr", ...)`
- **Поведение (`okr/okr_move.py`, в отличие от `okr/okr.py:430–455` и `planning/result_transfer.py:209–219`):**
  - Работает на уже привязанном КР в пределах одного открытого плана (`draft` или `active`); `okr-assign` для непривязанного КР может делегировать в ту же логику.
  - Если у целевой цели другое `direction`: без `--allow-direction-change` → `ValueError` с указанием направлений; с `--allow-direction-change` → обновляются YAML `direction` и ссылка на направление в теле КР.
  - Обновляются: YAML `objective_id`, `objective`, CommonMark-ссылка на цель в теле КР (поддержка обеих существующих форм: голой `[Title](...)` из `KeyResults.create` в `okr.py:408` и `Цель плана — [Title](...)` из `assign_objective` в `okr.py:449`, по аналогии с `result_transfer.py:153`), `planOrder.resultOrder` (удаление из старой цели, вставка в новую), `weights` (перенос веса; при сумме `!= 100%` выводится предупреждение в `preview`).
  - **Сохраняются нетронутыми:** `taskIds` (связи КР→Задачи и сами карточки `Tasks/*.md`), `contextProjects`, `criteria` и `criteriaEvents`, `metricBindings` (привязаны к `(resultId, criterionId)`), `outcomeHistory["result/<kr_id>"]`.
  - **Аудит и отсутствие шума:** в `draft` **НЕ создаёт** записи в `resultTransfers` и `decisions` (пишется только технический `linksHistory` / `op_log`); в `active` добавляет запись в `linksHistory` с `reason`/`planId` без создания ложного межпланового переноса `resultTransfers`.

### 6.3 Переименование плана (`plan-rename`)
- CLI: `plan-rename <plan_id> --title "..." [--period YYYY-Q[1-4]] [--sync-filename] [--preview] [--token <token>]`
- HTTP: `POST /api/plan/rename`
- MCP: `plan_gantt(action="rename", ...)`
- Запрещено на `status == "closed"` (`ConflictError`, `CYCLE_SEAL` и снимок неприкосновенны).
- На `draft` и `active`: обновляет YAML `title` (и `period` при передаче, не меняя `status`) и `# <title>` в теле карточки; при `--sync-filename` переименовывает `.md`-файл через `vault/lifecycle/rename_move.py` с переписыванием всех ссылок на карточку (`[...](Plans/...)` и wikilinks) и state-путей.

### 6.4 Единый контракт `--owner-confirmed --reason` в `gantt-outcome`
Выравнивается с контрактами `task-readiness --owner-confirmed --reason` (`okr_progress_cli.py:42`, `readiness_events.py:165–173`) и `okr-criterion-resolve --owner-confirmed --reason` (`okr_cli.py:118`, `okr_criteria.py:84–101`):
- `interfaces/cli/plan_tree.py:35–62,106–127`: добавить `--owner-confirmed` (`action="store_true"`), `--reason` и зафиксировать `--mode` `choices=("deadline", "monthly_metric", "quarterly_metric", "metric")`.
- `planning/gantt_outcomes.py:61–152` (`set_outcome`) и `mcp_plan_report.py:54–92`: принимать `owner_confirmed: bool = False`, `reason: str = ""`.
- `okr/plan_outcomes.py:113–121`:
  - **Защита решений владельца (`plan_outcomes.py:114–116`, по аналогии с `okr_criteria.py:255,331` и `readiness_events.py:139`):** если `event["actor"] == "ai"` и текущее состояние имеет `before.get("actor") == "manual"` (либо `before.get("proposalActor") == "manual"` при изменении `proposedMonth`), изменение **по-прежнему блокируется** (`ConflictError("Решение владельца можно изменить только вручную.")`) даже при `owner_confirmed=True`. Дополнительно, если `before.get("ownerConfirmed") is True` (включая подтверждённые `actor="ai"` решения), последующий вызов с `actor="ai"` и `owner_confirmed=False` **блокируется** (`ConflictError`), чтобы неподтверждённый AI-вызов не перезаписывал ранее подтверждённое владельцем решение.
  - **Безисточниковый путь при `owner_confirmed=True`:** когда `before.get("actor") != "manual"`, при `owner_confirmed=True` требовать непустой `reason` и **НЕ требовать** `sources` в Markdown-заметках (ни для `start`/`due`/`dueMonth`/`dueQuarter`, ни для `completed`/`confirmedOnTime`). В событии фиксируются `ownerConfirmed: True`, `reason`, `actor`.

### 6.5 Покрытие OKR-мутаций и `plan.close` журналом `ops` и откатом `ops undo`
- Интегрировать в `ops_recovery.commit_journaled_tx` и `vault/ops_undo.py:19` (`SUPPORTED_UNDO_COMMANDS`):
  - `okr.create`, `okr.delete`, `okr.rename`, `okr.move`, `okr.order`, `okr.weights`, `okr.criterion_rename`, `okr.criterion_delete`;
  - `plan.scope`, `plan.activate`, `plan.rename`, `plan.delete`, `plan.carryover`;
  - `gantt.outcome`, `task.readiness`;
  - `plan.close` (`Cycles.close`).
- **Контракт отката `plan.close` (через `ops undo <op_id>`):**
  - Разрешён, пока после `plan.close` по данному `plan_id` и затронутым карточкам не зафиксировано более поздних мутаций (`ops` или пост-закрытых изменений).
  - При наличии более поздних операций `ops undo` отказывает с перечислением блокирующих `op_id` (требуя отката цепочки сверху вниз, без порчи `CYCLE_SEAL`).
  - При успешном откате восстанавливает `Plans/<plan>.md` (снимает `CYCLE_SEAL`, секцию `## Итог цикла` и таблицу `SNAPSHOT_*`) и предзакрытое состояние `Settings/State/plans/<plan_id>.json` с возвратом `status: "active"`.

### 6.6 Мастер переноса квартала (`plan-carryover`)
- **Назначение:** перенос незавершённой работы из `closed` или `active` плана в **новый `draft`-план** (либо существующий `draft`) следующего квартала.
- **Точки входа:**
  - CLI: `plan-carryover <source_plan_id> --period YYYY-Q[1-4] (--title "..." | --target-plan <draft_id>) [--selection-json <path|->] [--exclude-status completed,cancelled,archived] [--preview] [--token <token>]`
  - HTTP: `POST /api/plan/carryover`
  - MCP: `plan_gantt(action="carryover", ...)`
  - Web UI: кнопка «Подготовить следующий квартал» / мастер `gantt-carryover-modal.js`
- **Входы `selection` и выбор исключённых/завершённых элементов:** список `{objectiveId, carryObjectiveTitle?, results: [{resultId, carryTitle?, mode: "keep" | "new_kr", taskIds?: [...]}]}` + `excludeTaskStatuses` (по умолчанию исключает завершённые/отменённые/архивные задачи).
  - **Выбор `excluded` целей и КР из источника:** `plan-carryover` разрешает явно выбирать для переноса цели и КР, отмеченные `exclusion` в исходном плане (например, `Цель 3`, `КР 3.1`, `КР 3.2` в `OKR Q4 2026`), при переносе очищая их `exclusion` в новом `draft`-плане.
  - **Многокритериальная фильтрация завершённых задач (`excludeTaskStatuses`):** поскольку у завершённой задачи может быть заполнена дата `completed` без явного YAML-скаляра `status` (как у задачи `Q4 2026 · 3.1.х1` с `completed: "2026-12-02"`), фильтр проверяет совокупно: `task.get("completed")`, `terminalState`, `resolution`, `statusGroup`, `task.get("status")` и нахождение карточки в `Archive/`.
- **Правила атомарной транзакции (`write_lock` + `--preview` → `--token` + `op_log`):**
  1. Исходный план (`sourcePlanId`), его `CYCLE_SEAL`, `SNAPSHOT_*` и показатели прошлого квартала **НЕ модифицируются** (гарантия неизменности `OKR Q4 2026` и `73,23%`).
  2. Целевой план создаётся со `status: "draft"` и `period: targetPeriod` (или дополняется при передаче существующего `draft`).
  3. Перенесённые задачи (`Tasks/*.md`) **сохраняют свои стабильные ID** (карточки задач не дублируются; при устаревших датах `due < start(targetPeriod)` в `preview` выводится пометка для перепланирования без принудительного сброса истории).
  4. Определения критериев/метрик (`title`, `unit`, `operator`, `period`, `mode`, `ratio`, `proportional`, `shortLabel`) могут переноситься в новый КР, **НО** фактические измерения (`measurements`), оценки готовности (`readiness`) и резолюции прошлого квартала **НЕ переносятся** — новый квартал стартует чистым.
  5. В `planOrder` целевого плана фиксируется порядок перенесённых целей и КР.

---

## §7. Поведение UX/UI, режим показа драфта (`draftShowMode` + `?draft=1`) и единая форма КР

### 7.1 Разрешение Пересечения 1: `draftShowMode`, `?draft=1` и блокировка мутаций
Модули: `draft-mode.js` (новый хелпер), `gantt-present.js`, `gantt-report.js`, `gantt-view.js`, `gantt-board.js`, `gantt-okr-board.js`.

1. **Каноническое правило вычисления `draftShowMode`:**
   - Если в URL-хэше задан `?draft=0` → `draftShowMode = false` (принудительный полный рабочий вид).
   - Иначе если в URL-хэше задан `?draft=1` → `draftShowMode = true` (ручной предпросмотр драфта, работает и для `draft`, и для `active` планов).
   - Иначе (по умолчанию): `draftShowMode = (plan.status === "draft") || (plan.status === "active" && !data.readOnly && !data.snapshotId && (today < startOfQuarter || asOf < startOfQuarter))`.
   - `startOfQuarter` вычисляется через `planQuarter(plan)` (приоритетно `plan.period` / `plan.start`, fallback `namedQuarter(plan.title)`). На закрытых планах (`closed` / `readOnly` / `snapshotId`) автоактивация не срабатывает, а переключатель скрыт.

2. **Размещение переключателя (`gantt-report.css:105`):**
   - Правило `body.gantt-present .period-tools { display: none; }` полностью скрывает `.period-tools` в режиме «Показ». Поэтому переключатель (`aria-pressed="true|false"` «Режим драфта») размещается в **`.gantt-head-actions`** рядом с `Ссылка`, `Печать`, `Показ` (на `#okr?plan=:id` — в **`.okr-period-head`**, `gantt-okr-board.js:244–245`). Для `draft`-плана в режиме `Показ` выводится компактный бейдж `Черновик` без лишних кнопок редактирования.
   - Явный `?draft=1` / `?draft=0` сохраняется в URL-хэше при переключении вкладок `Отчёт ↔ Гант ↔ Таблица ↔ OKR-доска`, в переходах `delivery-report.js:19–23` (`linkToPlan`), возвратах `gantt-okr-detail.js:248–249`, в режиме `Показ` (`?present=1&draft=1`) и при копировании ссылки (`ganttShareURL`).

3. **Точный перечень скрываемых и показываемых элементов при активном `draftShowMode`:**

| Элемент интерфейса | Поведение при `draftShowMode = true` (`status: "draft"` или `?draft=1`) |
|---|---|
| **Шапка экрана и режим «Показ»** | Скрыть `.period-readiness-date` («Готовность на ...» при отсутствии ненулевых фактов), `.gantt-total`, а в режиме «Показ» (`gantt-present.js:173–179`) — KPI-пилюли накопленного факта/отклонений (`.gantt-kpi-pill.is-progress`, `.is-done`, `.is-milestones`, `.is-delay`, `.is-overdue`). Вывести нейтральный бейдж `Драфт плана · без текущих %`. |
| **Заголовок Цели и КР (Отчёт / Гант)** | Скрыть `.period-objective-progress`, `.period-result-progress`, `.gantt-goal-progress`, `.period-acceptance` («ожидает приёмки»), `.delivery-composition` (для `status: "draft"`), а также `<td class="gantt-percent">` (`renderPercentageCell` в `gantt-board.js:191`) в «Ганте» и «Таблице» (выводить `Запланировано` или `—`). Вес КР (`40%`, `60%`) **остаётся видимым**. |
| **Проектный КР (`deadline`)** | Показывать `Плановое начало`, `Срок` (`deliveryMonth` / `due`) и список связанных задач. Скрыть `workReadiness` `%`, `.gantt-fill` внутри полосы Ганта (рисовать пустую плановую полосу), бейджи просрочки/задержки `%`. |
| **Ежемесячная метрика (`monthly_metric`)** | Все 3 месяца показывают целевые пороги (с учётом `monthlyTargets[M]`) и статус `Запланировано`. Факты, `displayNote`, нули, `closedMonths` (`0 из 3`), красные/жёлтые плашки и квартальный `%` скрываются. |
| **Квартальная метрика (`quarterly_metric`)** | Показывать целевой порог (`Цель ≥ 60%`), пустой плановый трек без заливки и статус `Запланировано`. Скрыть текущий `%`, факт замера и `trend[]`. |
| **OKR-доска (`#okr?plan=:id`)** | Скрыть столбец/чипы текущей готовности `%` и `met`-статусы замеров, оставив веса КР, формулировки критериев, пороги и привязанные инициативы. |
| **Правый инспектор и карточка КР (`#okr/:id`)** | В инспекторе (`gantt-detail-panel.js:277`, `gantt-detail-facts.js:60–85,152–160`, `gantt-detail-text.js:11–14,30–36`) скрыть `group.progress.value`, `childValue`, `task.readiness` `%` и кнопку `Изменить готовность`. На `#okr/:id` (`gantt-okr-detail.js:272–286`) скрыть `Готовность результата %` и `Готовность инициатив %` (подменять на `Драфт · без текущих %` / `Запланировано`). |

4. **Блокировка мутаций и защита снимков в `?draft=1`:**
   - Кнопка `Сохранить снимок` (`gantt-report.js:154`) блокируется (`disabled` + `title`: «Выйдите из режима драфта, чтобы сохранить снимок факта»).
   - Инлайн-правка готовности задач (`gantt-board.js:82–90`) и быстрый ввод замера по клику в `?draft=1` заблокированы.
   - `?draft=1` — чисто проекционная фильтрация отображения: не отправляет POST-запросов и не мутирует данные.

### 7.2 Вкладка «Отчёт» (`#plan/:id?tab=report`) и режим «Показ» (`Present`)
Модули: `gantt-report.js`, `gantt-report-content.js`, `delivery-report.js`, `delivery-metric-band.js`, `metric-caption.js`, `gantt-report.css`.

1. **Четырёхуровневая раскладка внутри каждой Цели (`layoutBand`), с сортировкой по `resultOrder` внутри полосы:**
   - **Уровень 1 (`layoutBand === "monthly_metrics"`):** полноширинные карточки `monthly_metric` (`teal`, `4px`, иконка `pulse`, бейдж `Ежемесячная метрика`, бейдж веса `%`, `closedMonths` строго `N из 3 мес.`, где `N = closedMonths.met`, с подсказкой `закрыто k из 3 мес.`, и квартальный `%` или `Запланировано`) и 3-колоночная сетка ячеек строго под `report.months` (`Январь | Февраль | Март`).
   - **Уровень 2 (`layoutBand === "quarterly_metrics"`):** полноширинные карточки `quarterly_metric` (`royal indigo`, `4px`, иконка `target`, бейдж `Метрика квартала`, бейдж веса `%`), прогресс-бар `факт / цель` и строка `trend[]` (`Динамика: Янв ... → Фев ... → Март ...`).
   - **Уровень 3 (`layoutBand === "month_grid"`):** 3-колоночная сетка `.period-months.delivery-grid` (`Январь | Февраль | Март`) для `deadline`-КР с бейджем веса `%`. Компактная карточка не выводит `Цель Да`. КР вне `report.months` попадают в `.delivery-other`.
   - **Уровень 4 (`layoutBand === "unscheduled"`):** «Требуется определить срок» (`.delivery-undated`) содержит **только** `deadline`-КР с `deliveryMonth === null`; при пустом списке блок не рендерится.

2. **Эталонный макет (на реальных данных `OKR Q1 2027`):**

```text
Цель 1 · Поддерживать стабильность прода регулярными стресс-тестами и развивать качество их профиля    [Готовность]
─────────────────────────────────────────────────────────────────────────────────────────────────────────────────
[НАБЛЮДАЕМАЯ МЕТРИКА ЦЕЛИ · только при наличии owner="objective", weight=0 · приглушённая плашка под саммари]
─────────────────────────────────────────────────────────────────────────────────────────────────────────────────
[УРОВЕНЬ 1 · ЕЖЕМЕСЯЧНЫЕ МЕТРИКИ (monthly_metrics · teal · 4px)]
┃ [~ Ежемесячная метрика · 40%] КР 1.7 · Ежемесячно проводить ≥ 4 валидных стресс-тестов прода...   1 из 3 мес. · 75%
┣━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┫
┃           ЯНВАРЬ             ┃           ФЕВРАЛЬ            ┃                      МАРТ                       ┃
┣━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╋━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╋━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┫
┃ Прогоны (≥4):  5 / 4  [✓]   ┃ Прогоны (≥4):  4 / 4  [✓]   ┃ Прогоны (≥4):   Запланировано (цель ≥4)         ┃
┃ Факт/таргет:   128%   [✓]   ┃ Факт/таргет:   96%    [✕]   ┃ Факт/таргет:    Запланировано (цель ≥100%)      ┃
┃ 117к vs 91к/ч                ┃ 87к vs 91к/ч                 ┃                                                 ┃
┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┻━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛
[УРОВЕНЬ 3 · ПРОЕКТНЫЕ КР (month_grid · slate-blue · 3px · суммарный вес 60%)]
┌──────────────────────────────┬──────────────────────────────┬─────────────────────────────────────────────────┐
│ [Проект · 10%] КР 1.1 Орк.   │ [Проект · 10%] КР 1.3 Самов. │ [Проект · 10%] КР 1.4 Замены товаров            │
│ 11.01 → 22.01                │ 25.01 → 12.02                │ 15.02 → 05.03                                   │
├──────────────────────────────┼──────────────────────────────┼─────────────────────────────────────────────────┤
│ [Проект · 10%] КР 1.5 Треб.  │ [Проект · 10%] КР 1.2 light. │ [Проект · 10%] КР 1.6 Возврат Surge             │
│ 11.01 → 29.01                │ 18.01 → 26.02  [70%]         │ 15.02 → 26.03                                   │
└──────────────────────────────┴──────────────────────────────┴─────────────────────────────────────────────────┘
(Блок «Требуется определить срок» скрыт, так как у всех deadline-КР заданы сроки)

Цель 3 · Повысить эффективность эксплуатации и прозрачность платформы НТ                             [Готовность]
─────────────────────────────────────────────────────────────────────────────────────────────────────────────────
[УРОВЕНЬ 2 · КВАРТАЛЬНАЯ МЕТРИКА (quarterly_metrics · royal indigo · 4px)]
┃ [(◎) Метрика квартала · 60%] КР 3.1 · Через единую платформу НТ проводится ≥ 60% стресс-тестов прода
┃ Факт: 45% / Цель ≥ 60%   [████████░░░░]   Динамика: Янв 20% → Фев 45% → Март —
─────────────────────────────────────────────────────────────────────────────────────────────────────────────────
[УРОВЕНЬ 3 · ПРОЕКТНЫЕ КР (month_grid · slate-blue · 3px)]
┌──────────────────────────────┬──────────────────────────────┬─────────────────────────────────────────────────┐
│                              │ [Проект · 40%] КР 3.2 ·      │                                                 │
│                              │ Черновик отчёта 11.01→26.02  │                                                 │
└──────────────────────────────┴──────────────────────────────┴─────────────────────────────────────────────────┘
```

3. **Полировка Report и Present (Блок 4 · P1 + существующий §3.1):**
   - **Готовность (`row.readiness` вместо `row.workReadiness`):** в `delivery-report.js:8–17` `readiness()` читает `row.readiness`, `row.hasEstimates`, `row.readinessBasis`, `row.awaitingAcceptance` (с `readinessLabel(row.readinessBasis)` из `gantt-okr-values.js`).
   - **Единое `Запланировано` до начала квартала:** если `asOf < startOfQuarter` (либо включён `draftShowMode`) и нет фактических замеров/подтверждений, все `deadline`-КР (как без оценок, так и с `0%` заготовкой) рендерятся единообразно как `Запланировано`, без смешения `≈0%` и `Запланировано`.
   - **Бейдж веса КР:** на каждой карточке КР в Отчёте и Показе выводится компактный бейдж веса (например `40%`), когда вес в цели задан (`weight != null`).
   - **Подавление избыточного `dueQuarter` цели:** в `delivery-report.js:157–166` и `delivery_markdown.py`, если `goal.outcome.dueQuarter === plan.period` (и не задана более точная дата `due`/`dueMonth`), дублирующая строка `Срок: I квартал 2027` под целью скрывается; выводится только при отличии от периода плана или при точной дате.
   - **Скрытие шума драфта в `Present`:** скрываются `.delivery-composition` при `status === "draft"` (и при отсутствии расхождений с `baselineComposition`), `.period-readiness-date` при отсутствии ненулевых фактов и пустые разделители.
   - **Селектор `Замеры` (`metricMonth`):** ограничен до `По дате отчёта (авто)` + 3 месяцев `report.months`; все 3 месяца в `monthly_metric` отображаются всегда; `activeMonth` лишь подсвечивает колонку рамкой `.is-active-month`.
   - **Подпись `displayNote` и адаптивность (`< 650px`):** `displayNote` (`<= 60` симв.) выводится под значением в ячейке (`min-width: 0; overflow-wrap: anywhere`); в `@container report (max-width: 650px)` (`gantt-report.css:111–121`; далее `122–130` — `@media (max-width: 680px)`) 3-ячеечная полоса `.delivery-month-series` перестраивается в `1fr` с заголовками месяцев.

### 7.3 Быстрый ввод замера по клику
Модули: `delivery-measure-modal.js`, `delivery-report.js`, `gantt-okr-tracking.js`, `gantt-okr-source.js`.
- Клик по строке критерия или `+ Замер` в ячейке месяца `M` (при активном плане и выключенном `draftShowMode`) открывает модалку с предвыбранным критерием/списком 1–3 критериев, порогом для месяца `M` (с учётом `monthlyTargets[M]`) и датой по умолчанию `min(today, monthEnd(M))`.
- Клиентская и серверная валидация: `date <= today` и проверка `date.slice(0, 7) === M` в быстром вводе месяца; поля `value` или `numerator`/`denominator` (`ratio=True`), `displayNote` (`<= 60` симв.), обязательный `sourcePicker()` (`gantt-okr-source.js`).
- При `409 Conflict` / ошибке цитаты ошибка отображается inline без сброса формы; при успехе `POST /api/plan/okr/observe` (или `/measure`) отчёт и Гант обновляются реактивно.

### 7.4 Вкладка «Гант» (`#plan/:id`)
Модули: `gantt-board.js`, `gantt-tree.js`, `gantt-metrics.js`, `gantt-axis.js`, `gantt-okr-layout.css`, `gantt-metrics.css`.
- **Сортировка при `grouping === "tree"`:** в `plan_outline` / `treeRows()` / `chartRows()` (`gantt-tree.js:116–134`, с учётом раннего возврата `if (!index.enabled) return rows` на `118`) КР внутри каждой Цели сортируются по приоритету `monthly_metric` (`0`) → `quarterly_metric` (`1`) → `deadline` (`2`), а внутри каждой группы — по `planOrder.resultOrder[objectiveId]`. Вложенные задачи остаются под своим КР.
- **`monthly_metric` и `quarterly_metric` на шкале:** 3-сегментная полоса `[M1, M2, M3]` для `monthly_metric` и единая полоса `[quarterStart, quarterEnd]` для `quarterly_metric`, обрезаемые по `[period.start, period.start + period.size)` на всех зумах (`14`, `42`, `quarter`, `fit`, `year`), с кликом в быстрый ввод (когда не `draftShowMode`).
- **Заголовок Цели `.gantt-goal-band` (`gantt-board.js:151–155`):** отображать `entry.readiness` (`entry.hasEstimates`, tooltip через `readinessLabel(entry.readinessBasis)`), а не `owner.workReadiness`.
- В левой ячейке КР добавляется цветовой акцент, SVG-иконка и бейдж типа (`kr-type-badge.js`); при наличии `taskIds` узел остаётся раскрываемым.

### 7.5 Вкладки «Таблица» (`#plan/:id?tab=list`) и OKR-доска (`#okr?plan=:id`)
Модули: `gantt-board.js`, `gantt-toolbar.js`, `gantt-outcome-row.js`, `gantt-okr-board.js`.
- **Колонка `Тип` (`8` колонок вместо `7`):** `timelineDates` (`gantt-axis.js:11–14`) содержит `5` колонок дат (`start`, `baseline`, `due`, `forecast`, `completed`), поэтому сейчас в режиме `list` таблица имеет `1 + 1 + 5 = 7` колонок. При добавлении колонки `Тип` сразу после `КР и инициативы` таблица `list` получает `1 + 1 + 1 + 5 = 8` колонок:
  - в `gantt-board.js:376–392` добавить заголовок `<th>Тип</th>` между названием и `Готовность`;
  - в `gantt-board.js:205,247–274,310–311` вставить ячейку `Тип` перед `renderPercentageCell` (или `title.colSpan = 2` для строк без типа) и **сохранить** `colSpan = Object.keys(timelineDates).length` (`5`) на `rest` spacer и для строк задач (а в `gantt-board.js:179` оставить `title.colSpan = 3` строго для `goal` в `chart` mode);
  - в `gantt-outcome-row.js:94–103,155–166` (`renderOutcomeRow`) в режиме `list` задавать `lead.colSpan = 3` (в `chart` — `2`) и `cell.colSpan = Object.keys(timelineDates).length` (`5`, итого `3 + 5 = 8`);
  - для `monthly_metric` / `quarterly_metric` столбцы `Начало`, `Базовая дата плана`, `Прогноз`, `Факт завершения` выводят `—`, а `Согласованный срок` — `Ежемесячно · Q1 2027` / `Квартал · Q1 2027`.
- **Фильтр по типу КР (`?krKind=...`):** в тулбаре `gantt-toolbar.js` (при наличии `objectives`) и на `#okr?plan=:id` (`gantt-okr-board.js`) — селект `Все типы | Ежемесячные метрики | Квартальные метрики | Проектные КР`.

### 7.6 Web UI ↔ API/CLI паритет (Блок 4 · P1)
1. **Панель и список критериев на карточке КР (`gantt-okr-detail.js:70–104` + новый `gantt-okr-criterion-actions.js`, `gantt-okr-tracking.js:178–194`):**
   - отображение и инлайн/модальное управление для каждого критерия: `weight` (`/api/plan/okr/criterion-weight`), `shortLabel` (`/api/plan/metric`) и `title` (`/api/plan/okr/criterion-rename`), резолюция `measured | accepted_by_stakeholder | cancelled` (`/api/plan/okr/criterion-resolve`), удаление чистого критерия (`/api/plan/okr/criterion-delete`).
2. **Аллокаторы весов (`gantt-weight-modal.js`, `Σ = 100%`):**
   - Модалка **"Веса КР в цели"**: вызывается с доски OKR и из шапки Цели в Отчёте; список активных КР цели с числовыми полями (0..100%), кнопками «Поровну» и «Нормировать до 100%», живым индикатором `Σ = X%` и атомарным сохранением через `POST /api/plan/okr/weights` (`scope: "objective"`).
   - Модалка **"Веса инициатив в КР"**: вызывается из КР на доске/карточке КР; те же контролы и сохранение через `POST /api/plan/okr/weights` (`scope: "key_result"`).
3. **Быстрые действия в edit-режиме Отчёта (`gantt-report.js` + `delivery-report.js`):**
   - Доступны только при `ctx.editing` (вне `Present` и вне `closed`):
     - в шапке отчёта: `+ Цель`;
     - на цели: `+ КР`, `Веса КР`, `Переименовать`, `↑ / ↓`, `Удалить`;
     - на КР: `Редактировать` (открывает единую форму КР), `Перенести` (модалка `okr-move`), `↑ / ↓`, `Удалить / Исключить`.

### 7.7 Разрешение Пересечения 3: Единая форма КР (`gantt-kr-form.js`) и атомарное создание/переключение типа
Модули: `gantt-kr-form.js` (заменяет `resultEditor` в `gantt-okr-forms.js:121–145`), `gantt-outcome-form.js`, `gantt-okr-tracking.js`, `gantt-toolbar.js`, `interfaces/web/okr_create_web.py`.

1. **Точки входа:** `#okr?plan=:id` (`+ Добавить КР`), `#plan/:id` (`+ Добавить -> Ключевой результат` в `gantt-toolbar.js` и `+ КР` на цели в Отчёте), а также редактирование типа/параметров существующего КР.
2. **Единый состав полей формы:**
   - **Общие поля:** Цель (`objectiveId`), Название КР (`title`), Вес КР в цели (`weight`), Тип КР (`krKind`: `monthly_metric | quarterly_metric | deadline`), Контекстный проект (`contextProjectId`), Связанные задачи (`taskIds`).
   - **При `krKind === "deadline"`:** `start`, срок (`due` / `dueMonth` / `dueQuarter`), при редактировании — `reason` / `ownerConfirmed`; секция числовых критериев свёрнута в `<details>Дополнительно</details>`.
   - **При `krKind === "monthly_metric"` / `"quarterly_metric"`:** поля `start`/`due` скрыты; динамический конструктор **1–3 критериев (`criteria[]`)** со схемой `okr_criteria.py:115`: `title`, `shortLabel` (`<= 80` симв.), `kind` (`"numeric" | "boolean"`), `period` (`"month"`/`"quarter"`/`"point"`), `mode` (`"every"`/`"once"`), `unit`, `operator` (`<= | >= | =`), `target`, `baseline`, `ratio`, `proportional`, `primary`, `weight`, и для `monthly_metric` — сетка `monthlyTargets` на 3 месяца квартала плана.
3. **Атомарный контракт `POST /api/plan/okr/create` (+ CLI `okr-create` + MCP `create_kr`):**
   - Обязательные: `title`, `requestId`, `objectiveId` (или `objective` + `direction` для standalone в CLI).
   - Опциональные: `krKind`, `unit`, `target`, `weight`, `contextProjectId`, `taskIds`, `outcome` (`{start?, due?, dueMonth?, dueQuarter?, reason?, ownerConfirmed?}`), `criteria[]` (`list[CriterionDraft]`).
   - **Гарантия атомарности:** вся валидация и запись выполняются под одной **`storage.write_lock(root)`** (`core/storage.py`). При любой ошибке валидации откат транзакции полный — не создаётся ни `.md`-файл, ни `key_results/<id>.json`, ни `outcomeHistory`/`metricBindings`/`weights`/`contextProjects`.
   - `unit`/`target` в frontmatter выводятся из первичного числового критерия (или legacy `unit`/`target`), а `krKind`, `outcome`, `criteria`, `weight`, `contextProjectId` включаются в `request_identity()` (`okr_core.py:544–551`) для честной идемпотентности по `requestId`.
4. **Неразрушающее переключение `krKind` у существующего КР:**
   - Связанные задачи, `measurements`, `criteriaEvents` и `linksHistory` **никогда не удаляются**.
   - `deadline → monthly_metric | quarterly_metric`: передаёт `clearDeadline = true` + непустой `reason` (с `ownerConfirmed`); при отсутствии критериев предлагает добавить 1–3 критерия.
   - `monthly_metric | quarterly_metric → deadline`: вызывает `set_outcome(mode="deadline", ...)` с сохранением истории критериев (скрываются в компактном отчёте).
   - `monthly_metric ↔ quarterly_metric`: меняет `mode` с `reason`; при несовпадении `period` критерия запрашивает `ownerConfirmed = true` для `criterion-target` с сохранением истории замеров.

### 7.8 Пустые, частичные и ошибочные состояния UI
| Экран / элемент | Состояние данных | Поведение и отображение UI |
|---|---|---|
| **Отчёт: Цель без метрических КР** | Только `deadline`-КР | Верхние полосы не рендерятся; сразу отображается 3-колоночная сетка `month_grid`. |
| **Отчёт: Цель без `deadline` без срока** | Все `deadline` имеют `deliveryMonth` | Блок «Требуется определить срок» полностью отсутствует в DOM. |
| **Отчёт: метрический КР без критериев** | `krKind != "deadline"`, `criteria == []` | Полоса рендерится в стиле типа (`teal`/`indigo`), внутри плашка: «Критерии не настроены» + кнопка `Настроить критерий` (в edit-режиме / ссылка на `#okr/:id`). Не попадает в `unscheduled`. |
| **Отчёт: `monthly_metric` до конца 1-го месяца (`k == 0`)** | Закрытых месяцев `0`, в `M1` есть/нет `interim` | В шапке КР статус `Запланировано` (или `Идёт · предварительно`), `0%` **не показывается**. В ячейке `M1`: факт с пометкой `Идёт · предварительно` или `Ожидает замера`. |
| **Отчёт: закрытый месяц без замера (`missing`)** | `M < cutoff[:7]`, замера нет | Ячейка показывает иконку `alert`, статус `Нет замера` (`--danger`), целевой порог и ссылку `+ Ввести замер`; `S(M) = 0%`. |
| **Отчёт: недоступный источник (`unavailable`)** | `source.unavailable === true` | Значение и `displayNote` скрыты (`protect_evidence_text`), статус `Нет доступа` (`--warn`), `readiness == null` + флаг `Требуется сверка`, без подмены на `0%`. |
| **Отчёт / Таблица: фильтр `krKind` дал 0 строк** | Активен фильтр `krKind` | Пустое состояние «Нет ключевых результатов выбранного типа» + кнопка `Сбросить фильтр`. |
| **Гант: окно зума вне квартала** | `period` не пересекает `[M1..M3]` | Сегменты вне окна обрезаются; пустая полоса в `.gantt-lane` не рисуется (сохраняется строка слева + бейдж типа). |
| **Быстрый замер / аллокатор: `409` или ошибка** | Конфликт ревизии / `400`/`422` | Inline-ошибка внутри модалки без потери введённых данных + кнопка обновления при `409`. |
| **Сетевая ошибка загрузки отчёта/плана** | `5xx` / timeout | Баннер ошибки с кнопкой `Повторить` без потери URL-параметров (`?draft=1`, `?present=1`). |

---

## §8. Контракт `gantt-report` v2, API/CLI/MCP и архитектурные ограничения (`AGENTS.md`)

### 8.1 Расширение JSON-схемы `gantt-report` v2 (`delivery_types.py`, `delivery_projection.py`, `gantt_report_cli.py`)
В корне `DeliveryReportContent` и `GanttReportData`:
- пробросить `period: str` (из YAML плана при наличии), `status: "draft" | "active" | "closed"`, `start: str`, `end: str`.

На уровне каждого элемента `objectives[]` (`DeliveryGoal`):
- `metrics`: `list[DeliveryMetric]` — наблюдаемые метрики с `owner == "objective"` (`weight = 0`), иначе `[]`.

На уровне каждого элемента `objectives[].results[]` (`DeliveryResult`):
```json
{
  "id": "<kr-uuid>",
  "title": "...",
  "krKind": "monthly_metric | quarterly_metric | deadline",
  "layoutBand": "monthly_metrics | quarterly_metrics | month_grid | unscheduled",
  "weight": "0.4",
  "deliveryMonth": "2027-02 | null",
  "deliveryStatus": "agreed | proposed | unknown",
  "workReadiness": "70 | null",
  "workEstimated": true,
  "planned": false,
  "readiness": "75 | null",
  "readinessBasis": "monthlyMetricInterim | monthlyMetricPlanned | metric | metricPlanned | delivery | work | workEstimate | null",
  "hasEstimates": true,
  "awaitingAcceptance": false,
  "briefBasis": "<64-hex>",
  "metrics": [ /* сохранённый список DeliveryMetric[] для обратной совместимости */ ],
  "closedMonths": { "met": 1, "totalClosed": 2, "totalQuarter": 3 },
  "monthSeries": [
    {
      "month": "2027-01",
      "state": "future | interim | met | missed | missing | unavailable | stale | incompatible | noBase",
      "monthScore": "100 | null",
      "criteria": [
        {
          "id": "<criterion-uuid>",
          "title": "...",
          "shortLabel": "Прогоны",
          "kind": "numeric",
          "unit": "прогонов",
          "operator": ">=",
          "target": "4",
          "baseTarget": "4",
          "hasMonthOverride": false,
          "proportional": false,
          "weight": "0.5",
          "met": true,
          "measurement": {
            "date": "2027-01-28",
            "value": "5",
            "numerator": 5,
            "denominator": 5,
            "displayNote": "117к vs 91к/ч",
            "source": { "path": "...", "line": 12, "quote": "..." },
            "sources": [ { "path": "...", "line": 12, "quote": "..." } ]
          },
          "acceptedOn": null
        }
      ]
    }
  ],
  "quarterMetrics": [
    {
      /* DeliveryMetric с доп. полями: */
      "proportional": false,
      "trend": [
        { "month": "2027-01", "value": "20", "date": "2027-01-29", "displayNote": "...", "met": false },
        { "month": "2027-02", "value": "45", "date": "2027-02-26", "displayNote": "...", "met": false }
      ]
    }
  ]
}
```

**Правила заполнения и compact CLI (`gantt_report_cli.py`):**
1. `monthSeries` и `closedMonths` заполняются только при `krKind == "monthly_metric"`; `quarterMetrics` — только при `krKind == "quarterly_metric"`.
2. В `DeliveryMetricReading` и `monthSeries[].criteria[].measurement` для `ratio=True` сохраняются необязательные `"numerator"` и `"denominator"`.
3. Взаимоисключающий `layoutBand`: `monthly_metric` → `"monthly_metrics"`, `quarterly_metric` → `"quarterly_metrics"`, `deadline` + `deliveryMonth` → `"month_grid"`, `deadline` без `deliveryMonth` → `"unscheduled"`.
4. `trend[]` для `quarterly_metric`: группировка валидных наблюдений внутри квартала по `date[:7]` (последнее в месяце с доступным источником) только для отображения динамики; зачёт определяется последним валидным наблюдением квартала.
5. `briefBasis` (`delivery_projection.py:170`): для `monthly_metric` хэш-основание включает весь `monthSeries` (все 3 месяца) + связанные задачи.
6. `gantt_report_cli.py`: в `_small_metric()` добавить `shortLabel`, `proportional`, `displayNote`, `numerator`, `denominator`, `trend`; в `_small_row()` — `krKind`, `layoutBand`, `weight`, `closedMonths`, `monthSeries`, `quarterMetrics`, и сохранять `objectives[].metrics`.

### 8.2 Экспорт Markdown-снимков и `redact_gantt_report()` (`delivery_markdown.py`, `report_fragments.py`)
Для соблюдения инварианта `redact_gantt_report()` (`gantt_report.py:323–353`: `len(safe.splitlines()) == len(raw.splitlines())` и `safe == raw` при отсутствии ограниченных оригиналов):
1. **Расширение `visible_edition()` (`report_fragments.py:160–191`):** помимо `row["metrics"]`, редактировать (затирать значения и `displayNote` через `protect_evidence_text()`, помечать `unavailable`) наблюдения внутри `row["monthSeries"][].criteria[].measurement`, `row["quarterMetrics"][]` (включая `trend[]`) и `goal["metrics"][]`.
2. **Ветвление `delivery_lines(data, en)` в `delivery_markdown.py`:**
   - **Ветка совместимости (legacy v2 снимки, где ни у одного КР нет `"layoutBand"` И `goal.get("metrics")` пуст):** выполняется **побайтно прежняя** логика таблицы (`columns[month]` + `outside`), не меняющая сохранённые снимки (включая `OKR Q4 2026`).
   - **Ветка v2.1 (`any("layoutBand" in kr ...) or bool(goal.get("metrics"))`):** под целью выводятся строки `goal["metrics"]` (`1` строка/метрика), секция `monthly_metrics`, секция `quarterly_metrics`, 3-колоночная `month_grid` для `deadline` (без рендера булева `Цель — да`), секция `unscheduled` только при наличии таких КР; все фрагменты проходят через `_cell(...)` для строгого сохранения числа строк.

### 8.3 Сводная таблица контрактов CLI, Web HTTP и MCP
Во всех точках входа обновляются белые списки полей (`_FIELDS`, `data.keys() - ...`, `mcp_schemas/mcp_tools_planning.py`, `mcp_plan_report.py`, `mcp_compact.py`, `mcp_plan_budgets.py`).

| Операция | CLI (`interfaces/cli/`) | Web HTTP (`interfaces/web/`) | MCP (`interfaces/mcp/`) | Параметры и поведение |
|---|---|---|---|---|
| **Создание / статус плана** | `plan-create` (`planning_cli.py`) | `POST /api/plan/create` (`planning_web.py:166`) | `plan_gantt(action="create")` (`mcp_planning.py`, `mcp_schemas/mcp_tools_planning.py:69`) | `--period YYYY-Q[1-4]`, `--start`, `--end`, `--status draft\|active` (без `--status` сохраняет `creation_hash`) |
| **Активация плана** | `plan-activate` (`planning_cli.py`) | `POST /api/plan/activate` (`okr_lifecycle_web.py`) | `plan_gantt(action="activate")` (`mcp_planning.py`, `mcp_schemas/mcp_tools_planning.py:69`) | Переводит `draft → active`, фиксирует `baselineComposition` в state, пишет `op_log` |
| **Переименование плана** | `plan-rename` (`planning_cli.py`) | `POST /api/plan/rename` (`okr_lifecycle_web.py`) | `plan_gantt(action="rename")` (`mcp_planning.py`, `mcp_schemas/mcp_tools_planning.py:69`) | `--title`, опц. `--period`, `--sync-filename`, `--preview/--token`; запрет на `closed` |
| **Перенос квартала** | `plan-carryover` (`planning_cli.py`) | `POST /api/plan/carryover` (`okr_lifecycle_web.py`) | `plan_gantt(action="carryover")` (`mcp_planning.py`, `mcp_schemas/mcp_tools_planning.py:69`) | Создаёт/дополняет `draft`, переносит выбранные цели/КР/незавершённые задачи без старых замеров; `--preview/--token` |
| **Список / выбор планов** | `plan-list` (`planning_cli.py`) | `GET /api/plans`, `/api/plan/okr-options` (`planning_web.py:205,252`) | `plan_read(action="list")` (`mcp_schemas/mcp_tools_planning.py:10–17,413`) | `status in ("draft", "active", "closed")`; `okr-options` включает `draft` цели и планы |
| **Удаление / архивация OKR** | `record-delete`, `record-archive`, `okr-delete`, `plan-delete` | `POST /api/plan/okr/delete`, `/api/plan/delete` (`okr_lifecycle_web.py`) | `okr_manage(action="delete")`, `plan_gantt(action="delete")` | `--preview/--token`, сохранение общих `Tasks/` и `Projects/`, защита `active` с историей и `closed` |
| **Перенос КР между целями** | `okr-move` (`okr_cli.py`) | `POST /api/plan/okr/move` (`okr_lifecycle_web.py`) | `okr_manage(action="move_kr")` (`mcp_okr_tools.py`, `mcp_schemas/mcp_tools_planning.py:310`) | Same-plan перенос, `--allow-direction-change`, обновление `planOrder`/`weights`, без фейковых `decisions` в `draft` |
| **Порядок целей и КР** | `okr-order` (`okr_cli.py`) | `POST /api/plan/okr/order` (`okr_lifecycle_web.py`) | `okr_manage(action="reorder")` (`mcp_okr_tools.py`, `mcp_schemas/mcp_tools_planning.py:310`) | `objectiveOrder` / `resultOrder` в `planOrder`; сортировка внутри каждой `krKind`-полосы |
| **Переименование OKR / файла** | `okr-rename` (`okr_cli.py:35`) | `POST /api/plan/okr/rename` (`okr_web.py:68`) | `okr_manage(action="rename")` (`mcp_okr_tools.py:409`) | Опциональный `--sync-filename` на `draft` через `rename_move.py` (и `Plans/OKR/` в `record-rename`) |
| **Тип и срок КР** | `gantt-outcome` (`plan_tree.py:35`) | `POST /api/plan/outcome` (`planning_web.py:345`) | `plan_gantt(action="set_outcome")` (`mcp_plan_report.py:54`, `mcp_schemas/mcp_tools_planning.py:97,127–140`) | `mode in ("deadline", "monthly_metric", "quarterly_metric", "metric")`, `clearDeadline`, `--owner-confirmed --reason` |
| **Единое создание КР** | `okr-create` (`okr_cli.py:18`) | `POST /api/plan/okr/create` (`planning_web.py:170`, `okr_create_web.py`) | `okr_manage(action="create_kr")` (`mcp_okr_tools.py:351`, `mcp_schemas/mcp_tools_planning.py:327`) | Атомарно под `write_lock`: `krKind`, `outcome`, `criteria[]`, `weight`, `contextProjectId`, `taskIds`, `--owner-confirmed`, `--reason` |
| **Добавление / порог критерия** | `okr-criterion-add`, `okr-criterion-target` (`okr_cli.py:93,107`) | `POST /api/plan/okr/criterion`, `/criterion-target` (`okr_web.py:82,89`) | `okr_manage(action="criterion_add"\|"criterion_target")` (`mcp_okr_tools.py:156,184`, `mcp_schemas/mcp_tools_planning.py:338–339`) | `--weight`, `monthlyTargets` (`--month-target`/`--clear-month-targets`), `proportional` (`--proportional/--no-proportional`) |
| **Правка / удаление критерия** | `okr-criterion-rename`, `okr-criterion-delete` (`okr_cli.py`) | `POST /api/plan/okr/criterion-rename`, `/criterion-delete` (`okr_lifecycle_web.py`) | `okr_manage(action="criterion_rename"\|"criterion_delete")` (`mcp_okr_tools.py`, `mcp_schemas/mcp_tools_planning.py:310`) | Rename сохраняет ID/историю; delete блокируется при замерах/базах/резолюциях (`-> cancelled`), чистит `metricBindings` |
| **Пакетные веса** | `okr-weights` (`okr_cli.py`) | `POST /api/plan/okr/weights` (`okr_lifecycle_web.py`) | `okr_manage(action="set_weights")` (`mcp_okr_tools.py`, `mcp_schemas/mcp_tools_planning.py:310`) | `scope="objective"\|"key_result"`, инвариант `Σ = 100%`, 1 запись в `op_log` |
| **Запись замера** | `okr-criterion-measure`, `okr-measure` (`okr_cli.py:91,123`) | `POST /api/plan/okr/observe`, `/measure` (`okr_web.py:110`) | `okr_manage(action="criterion_measure"\|"measure")` (`mcp_okr_tools.py:372`, `mcp_schemas/mcp_tools_planning.py:310`) | `displayNote` (`--display-note`, `<= 60` симв.) через `ResultService.measure`; `source` обязателен |
| **Привязка метрик** | `gantt-metric` (`plan_tree.py:154`) | `POST /api/plan/metric` (`planning_web.py:488`) | `plan_gantt(action="set_metric")` (`mcp_plan_report.py:97`) | `owner="objective"` без требования `objective.outcome.mode=="metric"`, `weight=0`, `shortLabel` |
| **Отчёт, прогресс, Гант** | `gantt-report`, `okr-progress`, `gantt` | `GET /api/plan/report`, `/okr-board`, `/api/plan` | `plan_read(action="report"\|"view")`, `okr_read(action="progress"\|"board"\|"show")` (`mcp_schemas/mcp_tools_planning.py:413,519`) | `period`/`status`, `krKind`, `layoutBand`, `weight`, `monthSeries`, `closedMonths`, `quarterMetrics` (`trend[]`), `objectives[].metrics`, `--as-of`; компактизация через `mcp_compact_metrics.py` |
| **Журнал и откат** | `ops list/show/undo` (`vault_cli.py:27–43,175,208`) | — (или системный undo) | `ops_undo` (`mcp_schemas/mcp_tools_planning.py:560`) | Покрытие всех OKR-мутаций и guarded `plan.close` в `SUPPORTED_UNDO_COMMANDS` |

### 8.4 Архитектурные ограничения, модульность и карта владения файлами (`AGENTS.md`)
1. **Ограничения Python-кодовой базы (`tests/test_architecture.py`, `tests/test_types.py`, `tests/test_packaging.py`):**
   - Сохранять `dependencies = []` в `pyproject.toml`, совместимость Python `>= 3.9` (`from __future__ import annotations`), `mypy second_brain` без ошибок.
   - Потолки: `<= 650` строк на файл, `<= 150` строк на функцию, `0` SCC, `0` межмодульных `_`-приватных обращений, `<= 5` корневых `.py`, все вызовы из `interfaces/` строго через `<domain>.api` (+ `core.{archive_reader,citations,evidence}`), fan-out entrypoint-ов `<= 12`.
   - **TypedDict:**
     - `core/types.py`: в `Record` добавить `period: str`, `start: str`, `end: str`; в `StateDocument` добавить `baselineComposition: dict[str, Any]`, `planOrder: dict[str, Any]`.
     - `planning/delivery_types.py`: в `DeliveryComposition` (`32–34`) добавить `addedCount: int` и `removedCount: int` (total=False или при обязательном расчёте); в `DeliveryReportContent` и `GanttReportData` добавить `period: str`, `status: str`, `start: str`, `end: str`; в `DeliveryResult` добавить `weight: str | float | None`, `krKind: str`, `layoutBand: str`, `monthSeries: list[dict[str, Any]] | None`, `closedMonths: dict[str, Any] | None`, `quarterMetrics: list[DeliveryMetric]`; в `DeliveryGoal` добавить `metrics: list[DeliveryMetric]`, `status: str`.
     - `okr/contracts.py`: расширить `ResultService.measure` параметром `display_note: str | None = None` и описать контракты новых операций.
   - **Вынос в новые сфокусированные модули (учитывая близость к 650 строкам в `planning_web.py` 647/650, `mcp_compact.py` 627/650, `okr_readiness.py` 611/650, `okr_core.py` 601/650, `okr.py` 537/650, `gantt_report.py` 525/650):**
     - `second_brain/okr/{monthly_metrics,okr_evidence,okr_move,okr_order,okr_weights,okr_create}.py` (подключённые в `okr/api.py`);
     - `second_brain/planning/{report_metrics,plan_lifecycle,plan_carryover}.py` (подключённые в `planning/api.py`);
     - `second_brain/vault/lifecycle/okr_lifecycle.py` (подключённый в `vault/api.py`);
     - `second_brain/interfaces/web/{okr_create_web,okr_lifecycle_web}.py` (делегация из `planning_web.py`);
     - `second_brain/interfaces/mcp/mcp_compact_metrics.py` (разгрузка `mcp_compact.py`).

2. **Ограничения Frontend JS/CSS/i18n (`tests/frontend-architecture.test.mjs`, `tests/workspace-language.test.mjs`):**
   - **Размеры и граф:** JS-модуль `<= 500` строк (hard ceiling `650`), функция `<= 150` строк; fan-out `<= 8` для доменных модулей (`<= 12` для entrypoint); `0` SCC; `0` `innerHTML`/`outerHTML`; `0` `window.*`/`globalThis.*`; `0` `fetch()` вне `shared/api.js`; `>= 85%` прямое unit-покрытие новых JS-модулей.
   - **Выделение новых JS-модулей (из перегруженных `gantt-board.js` 449/500 & 8/8, `gantt-okr-detail.js` 326/500 & 8/8, `gantt-okr-forms.js`, `delivery-report.js`):**
     - `web/gantt/draft-mode.js`, `web/gantt/kr-type-badge.js`, `web/gantt/delivery-metric-band.js`, `web/gantt/delivery-measure-modal.js`, `web/gantt/gantt-kr-form.js`, `web/gantt/gantt-weight-modal.js`, `web/gantt/gantt-carryover-modal.js`, `web/gantt/gantt-okr-criterion-actions.js`.
   - **CSS:** ровно **20** файлов в `CANONICAL_CSS_FILES` (новые `.css` запрещены!). Не добавлять правила в `web/gantt/gantt.css` (`444/450`); использовать `tokens.css` (`184/450`), `gantt-report.css` (`212/450`), `gantt-metrics.css` (`204/450`), `gantt-okr-layout.css` (`153/450`), `web/gantt/okr.css` (`352/450`, согласно `tests/frontend-architecture.test.mjs:1533`). Только CSS-переменные из `tokens.css`, `@media screen { :root[data-resolved-theme="dark"] { ... } }`, канонические breakpoints (`480`, `680`, `900`, `1200` + `@container`), `0` мёртвых CSS-классов.
   - **Локализация:** `0` файлов в `second_brain/web/en/`. Новые EN-строки добавлять в `second_brain/web/shared/messages/plan-edits.en.js` (`52` строки), который уже импортируется и раскладывается в `shared/messages/gantt.en.js:2–4` (не переполняя лимит `gantt.en.js` `664/666`); при выносе реэкспорта в `shared/i18n.js` обязательно удалить его из `gantt.en.js`, чтобы не нарушить проверку непересекающегося разбиения ключей (`tests/workspace-language.test.mjs:718–724`). Все новые русские ошибки сервера переводить в `second_brain/web-messages.en.json` без мёртвых ключей.

3. **Навыки агента (`.agents/skills/brain-plan/`):**
   - Синхронизировать `SKILL.md` и `references/{plans,okr,okr-progress,gantt,cycles}.md`: описать `draft`/`active`/`closed`, `plan-activate`, `plan-rename`, `plan-carryover`, `okr-delete`/`plan-delete`, `okr-move`, `okr-order`, `okr-weights`, `okr-criterion-rename/delete`, `krKind`, `--month-target`, `--proportional`, `--display-note`, `--owner-confirmed`, правило `owner="objective"` (`weight=0`) и запрет формальных булевых критериев «Цель: Да» на `deadline`-КР.

---

## §9. План поэтапной реализации (Волны P0 → P1 → P2) и обратная совместимость

### 9.1 Волны реализации
1. **Волна 1 (P0 — Фундамент драфта, статусы, CRUD и критерии):**
   - `status: "draft" | "active" | "closed"`, `PLAN_SCALARS`, `period`/`start`/`end`, `plan-activate` + `baselineComposition`, подавление диффа состава на `draft`, `Cycles.close` с запретом `draft`, `resolve_active_plan_id()` и `/api/plan/okr-options`.
   - Безопасное удаление/архивирование `key_result` / `objective` / `plan` (`--preview` → `--token`, сохранение общих задач и проектов), `okr-move` (включая `--allow-direction-change`), `plan-rename`, `okr-criterion-rename` и `okr-criterion-delete`.
2. **Волна 2 (P1 — Типы КР/метрики, порядок, отчёт/показ, UI-паритет и единая форма КР):**
   - Полная реализация 3 типов КР (`monthly_metric`, `quarterly_metric`, `deadline`), математика `okr-progress` (`monthlyTargets`, `proportional`, `displayNote`, отключение `workEstimate`-фоллбэка, `owner="objective"`), `gantt-report` v2.1 и `redact_gantt_report()`.
   - Явный `planOrder` (`objectiveOrder`, `resultOrder`) внутри `krKind`-полос, `okr-order`, опциональный `--sync-filename`.
   - Автоматический `draftShowMode` + `?draft=1` в `.gantt-head-actions`, полировка Отчёта и Показа (бейдж веса КР, скрытие дубля `dueQuarter`, единое `Запланировано`), UI критериев, аллокаторы весов (`Σ = 100%`), быстрые действия в Report edit-режиме и единая форма `gantt-kr-form.js` + атомарный `POST /api/plan/okr/create`.
3. **Волна 3 (P2 — `ops undo`, эргономика CLI, `plan-carryover`, навыки):**
   - Покрытие всех OKR-мутаций и guarded `plan.close` в `ops` / `ops undo` (`SUPPORTED_UNDO_COMMANDS`).
   - Единый `--owner-confirmed --reason` в `gantt-outcome` (с сохранением защиты `actor == "manual"`), одношаговый `okr-create`, пакетный `okr-weights`.
   - Мастер и CLI/HTTP/MCP `plan-carryover`, актуализация `.agents/skills/brain-plan/`.

### 9.2 Обратная совместимость
1. **`OKR Q4 2023 – OKR Q3 2026` (исторические закрытые планы без `deliveryContext`):** читаются через v1 без миграции файлов и без изменения снимков.
2. **`OKR Q4 2026` (закрытый план с `deliveryContext`, `CYCLE_SEAL` SHA-256 и `73,2300000000000000006%`):**
   - В `OKR Q4 2026` поле `"deliveryContext"` присутствует в `closedSnapshot`, поэтому живой `GanttReport._draft` (`gantt_report.py:408–414`) строит `delivery_report()` динамически из замороженного контекста (и может включать v2.1 поля `krKind`/`layoutBand`).
   - При этом сохранённые снимки в `ganttReports.snapshots` (рендерятся через legacy-ветку `delivery_markdown.py`), `frozen_rows()`, `okr_lines()` и `CYCLE_SEAL` (`73,2300000000000000006%`) остаются побайтно неизменными и проходят `CYCLE_SEAL` и `redact_gantt_report()`.
   - Поле `period` в ответах API никогда не включается в хэш `CYCLE_SEAL` и не требуется внутри ранее сохранённых снимков.
3. **Открытые планы без явного `status`:** трактуются как `status: "active"` (без изменения `creation_hash` при создании без `status`); старые записи `mode: "metric"` классифицируются лениво через `effective_kr_kind()` без принудительной миграции JSON.

### 9.3 Пошаговый чеклист приведения пилотного плана `OKR Q1 2027` (операционный этап после внедрения кода)
1. **Задать период плана:** добавить `period: "2027-Q1"` (и при необходимости `status: "draft"` до утверждения) в YAML frontmatter `Plans/OKR Q1 2027.md`.
2. **Восстановить `КР 1.7` и убрать временные обходы в Цели 1:**
   - снять исключение в `scopeHistory` с единого `КР 1.7` (`2f15e227...`, 2 критерия: `ab822a30` `≥ 4 прогонов` и `1b7e5742` `≥ 100 %`, оба `period="month", mode="every"`), установить `mode="monthly_metric"` с `clearDeadline=True` и вес `0.4` (40%);
   - удалить/исключить временные `КР 1.0а`, `КР 1.0б`, `КР 1.0в` (`699b834c...`, `d420a663...`, `956136ee...`).
3. **Нормализовать веса Цели 1:** распределить веса `КР 1.1–1.6` так, чтобы их сумма равнялась `0.6` (`0.4 + 0.6 = 1.0`) через «Распределитель весов цели» или `okr-weights`.
4. **Урегулировать Цель 3 (дубль `КР 3.1` и временные `КР 3.0а–3.0б`):**
   - снять конфликт двух КР с номером `КР 3.1`:
     - **Вариант А:** восстановить `faa2b456...` (`≥ 60%` стресс-тестов через платформу, вес `0.6`) как `quarterly_metric` (с критерием `b5e0f510` на `period="quarter"`), перенести/переоформить проектный `6b5e59a7...` в инициативу или отдельный КР, убрать `КР 3.0а`, `КР 3.0б`; задать вес `0.4` на `КР 3.2` (сумма `= 1.0`).
     - **Вариант Б:** если подтверждено разделение январской реализации (`6b5e59a7` `deadline`) и февральско-мартовской доли (`monthly_metric` с `monthlyTargets`), переименовать номера без дубля и согласовать веса до `1.0`.
5. **Проверить `objective/814363e6`:** убедиться, что у Цели 1 активное состояние `outcomeHistory` имеет `mode="deadline"`.

---

## §10. Объединённые критерии приёмки и контрольный прогон проверок

### 10.1 Сценарии группы A — Типы КР, метрики, расчёты и `?draft=1` (`M1–M8`)
| № | Сценарий и предусловия | Ожидаемый проверяемый результат |
|---|---|---|
| **M1** | **Восстановление `monthly_metric` без срока (`КР 1.7`):** `OKR Q1 2027` с `period: "2027-Q1"`, `КР 1.7` (`monthly_metric`, 2 критерия), `КР 1.1–1.6` (`deadline`), временные `КР 1.0а–1.0в` убраны. | В Отчёте `КР 1.7` рендерится в `layoutBand="monthly_metrics"` бирюзовой полосой **над** `КР 1.1–1.6` с 3 ячейками `Январь \| Февраль \| Март`; блок «Требуется определить срок» отсутствует; в Ганте (`grouping="tree"`) `КР 1.7` идёт первым под Целью 1 с 3 сегментами. |
| **M2** | **Различение всех 3 типов и адаптив `< 650px`:** в Цели 1 есть `monthly_metric` + `deadline`, в Цели 3 — `quarterly_metric` + `deadline`. | Все 3 типа различимы не только цветом (полоса 4px/3px, фон, SVG-иконка, бейдж, уровень); ни одна метрика не попадает в `unscheduled`; при ширине `< 650px` (`@container report`) `monthly_metric` складывается в 1 колонку с заголовками месяцев. |
| **M3** | **Одновременный показ 3 месяцев и быстрый ввод:** на `asOf = 2027-02-28` записать замеры за январь (`5` прогонов, `128%`, `displayNote="117к vs 91к/ч"`) и февраль (`4` прогона, `96%`, `displayNote="87к vs 91к/ч"`) через быструю модалку. | Все 3 месяца видны сразу независимо от `?metricMonth` (подсветка `.is-active-month`); шапка `КР 1.7` показывает `1 из 3 мес.` и `75%`; на `2027-02-15` февраль помечен `Идёт · предварительно`, а `okr-progress` равен `100%` (`k=1`). |
| **M4** | **Помесячные пороги `monthlyTargets` и операторы `<= / >= / =`:** задать `monthlyTargets={"2027-01": "3"}` при базовом `target="4"` и записать факт `3` за январь и `3` за февраль; проверить `proportional=True`. | Январь проходит по порогу `≥ 3` (`Выполнено`), февраль по `≥ 4` (`Ниже порога`); `definition_at("2027-01-31")` и `replay_event()` не дают ошибок; при `proportional=True` и `_factual_progress() == None` балл равен `0`. |
| **M5** | **Весовая сумма и отсутствие `workEstimate`:** Цель 1 с весом `0.4` на `КР 1.7` и `0.6` на `КР 1.1–1.6`; неизмеренный `КР 3.1` с 9 задачами (`24%`); добавить `gantt-metric --owner objective`. | При `k == 0` у `КР 1.7` и у неизмеренного `КР 3.1` `progress.value = null` (`workProgress` остаётся только для инспекции); при `k >= 1` `goal_progress` складывает `0.4 * KR1.7 + 0.6 * (KR1.1..1.6)`; наблюдаемая метрика Цели видна в `goal.metrics` без изменения КР. |
| **M6** | **Создание `deadline`-КР и неразрушающее переключение типа:** создать `deadline`-КР, затем переключить `deadline → monthly_metric` и обратно. | Булев критерий «Цель: Да» не создаётся (и скрыт в компактном отчёте); при переходе к метрике передаётся `clearDeadline=true` + `reason`, задачи и история сохраняются, `dueMonth` очищается; обратный переход не удаляет историю замеров. |
| **M7** | **Ручной режим показа драфта (`?draft=1`) на `active`-плане до старта квартала:** открыть `OKR Q1 2027` до `2027-01-01`. | Переключатель в `.gantt-head-actions` (виден и в `Показ`) включает драфт по умолчанию (переключается в `?draft=0` и обратно); скрыты `%` готовности, `.gantt-fill` и дата готовности; `Сохранить снимок` и инлайн-правки заблокированы. |
| **M8** | **Совместимость снимков и `redact_gantt_report()`:** открыть `OKR Q4 2023 – Q3 2026`, `OKR Q4 2026` и прогнать `redact_gantt_report()` / `delivery_lines()`. | Все исторические планы и `OKR Q4 2026` (`73,2300000000000000006%`, `CYCLE_SEAL`) открываются без ошибок; для чистых снимков сохраняется побайтовое равенство `safe == raw`. |

### 10.2 Сценарии группы B — Жизненный цикл драфта, CRUD, порядок, UI-паритет, `ops` и `carryover` (`L1–L9`)
| № | Сценарий и предусловия | Ожидаемый проверяемый результат |
|---|---|---|
| **L1** | **Жизненный цикл `draft` и `period`:** создать `draft`-план «Драфт OKR Q2 2027» (`period: 2027-Q2`), добавить 5 КР, удалить 1 КР, перенести 1 КР, открыть Отчёт и Показ. | Период `2027-Q2` определяется несмотря на слово «Драфт» в названии; строка `Исходный план — …` отсутствует; удалённый КР не оставляет следов; `resolve_active_plan_id()` не конфликтует с действующим `active`-планом Q1. |
| **L2** | **`plan-activate` и последующее исключение:** нажать «Утвердить план» (`plan-activate`), затем в `active`-плане исключить 1 КР через `plan-scope --exclude`. | До активации `composition` не показывает расхождения; в момент `plan-activate` фиксируется `baselineComposition` (`4 КР`), а последующее исключение показывает `Исходный план — 4 КР, актуальный — 3 КР`. |
| **L3** | **Защита истории при удалении `key_result`:** попытаться удалить `key_result` в `active`-плане с замером и в `closed`-плане; выполнить удаление чистого чернового КР с сохранением задач. | Оба защищённых удаления отклонены с понятной причиной (для `active` с фактами предложено `plan-scope --exclude`); при удалении чернового КР задачи в `Tasks/` и контекстные `Projects/` сохранены, `vault check --links` даёт `0` ошибок. |
| **L4** | **Same-plan `okr-move` и переименование:** переместить КР с 3 задачами и 1 контекстным проектом из Цели 1 в Цель 3 чернового плана (плюс проверка `--allow-direction-change` при разных направлениях); переименовать план через `plan-rename`. | Задачи, веса задач, критерии и контекст сохранены у прежнего ID КР; в Цели 1 КР отсутствует; в Отчёте нет ложной записи в `decisions`/`resultTransfers`; `plan-rename` обновляет название и блокируется на `closed`. |
| **L5** | **Критерии КР из Web UI:** переименовать критерий (`okr-criterion-rename`), удалить черновой критерий без замеров (`okr-criterion-delete`), затем отменить (при наличии замеров) и взвесить критерий в Web UI. | Все операции работают в UI; удаление критерия с замерами заблокировано с подсказкой `cancelled`; веса, названия, `shortLabel` и статусы обновлены; `check --links` — `0` ошибок. |
| **L6** | **Порядок `planOrder` и `--sync-filename`:** переименовать `КР 1.5` → `КР 1.1` (с `--sync-filename` в `draft`) и поднять его первым через `okr-order` (UI и CLI). | Карточка отображается первой внутри своей `krKind`-полосы в Отчёте, Ганте (`grouping="tree"`) и Таблице независимо от имени файла на диске; все ссылки после переименования валидны. |
| **L7** | **Полировка Отчёта/Показа, аллокатор весов и единая форма КР:** распределить веса 6 КР Цели 2 в модалке весов (и `okr-weights`), создать новый КР через `gantt-kr-form.js` / `POST /api/plan/okr/create`, открыть Отчёт и Показ. | Аллокатор контролирует `Σ = 100%` и сохраняет веса одной транзакцией; на карточках КР видны бейджи весов; при совпадении `dueQuarter === plan.period` лишний срок Цели скрыт; до старта квартала у всех `deadline` КР единый статус `Запланировано`; быстрые действия работают в edit-режиме Отчёта и скрыты в `Показ`. |
| **L8** | **`gantt-outcome --owner-confirmed` и `ops undo`:** выставить `start` и `due` на КР через `gantt-outcome --owner-confirmed --reason "Утверждено владельцем на защите драфта"` без внешней заметки-заглушки (при `before.actor != "manual"`), затем выполнить `ops undo`; проверить защиту ручного решения и откат `plan.close`. | Даты записаны без фиктивных `sources`; ручное решение (`actor="manual"`) по-прежнему защищено от перезаписи от имени `ai`; `ops list` показывает OKR-операции и `plan.close`, а `ops undo` чисто восстанавливает предыдущее состояние. |
| **L9** | **`plan-carryover` из закрытого `OKR Q4 2026`:** перенести 2 незавершённых КР и незавершённые задачи в новый `draft`-план, пропустив закрытую задачу `3.1.х1`. | Создан `draft`-план с новым `period`, прежними ID незавершённых задач, без завершённой `3.1.х1`, с чистыми критериями без старых замеров и при полном сохранении снимка `OKR Q4 2026` (`73,2300000000000000006%`). |

### 10.3 Канонические команды контрольного прогона
Реализация считается завершённой только при полном прохождении всех команд с `0` ошибок и `0` пропущенных тестов (с `PATH="/opt/homebrew/bin:$PATH"` для доступности Node и Chromium CDP):

```bash
PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v
PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs
python3 -m mypy second_brain
```

Контролируемые инварианты гейтов:
- `tests/test_architecture.py`: `0` SCC, `0` cross-module `_`-private обращений, Python-модули `<= 650` строк и функции `<= 150` строк, интерфейсные вызовы строго через `<domain>.api`.
- `tests/test_types.py` и `mypy second_brain`: полное покрытие `TypedDict` и аннотаций (`Python >= 3.9`, `dependencies = []` в `tests/test_packaging.py`). На `HEAD fe1ccca` запуск `.venv/bin/python -m mypy second_brain` имеет `14` предсуществующих baseline-ошибок в `9` несвязанных модулях; волны реализации обязаны вносить **`0` новых ошибок `mypy`** и проходить `mypy` без ошибок на всех новых и изменённых модулях.
- `tests/frontend-architecture.test.mjs`: ровно `20` CSS-файлов в `CANONICAL_CSS_FILES`, `<= 450` строк на CSS (`gantt.css` не тронут), JS-модули `<= 500` строк и функции `<= 150` строк, fan-out `<= 8`/`<= 12`, `0` SCC, `0` raw hex, `0` мёртвых CSS-классов, `0` `innerHTML`, `0` `window.*`/`globalThis.*`, `0` `fetch()` вне `shared/api.js`, `>= 85%` прямое покрытие новых JS-модулей.
- `tests/workspace-language.test.mjs`: `0` файлов в `second_brain/web/en/`, `100%` EN-перевод новых `uiText` (в `plan-edits.en.js`) и `web-messages.en.json` без мёртвых ключей, `0` пропущенных Chromium CDP E2E тестов.
