---
type: doc
schema_version: 1
updated: 2026-12-12
status: completed
---

# План упрощения и оздоровления кодовой базы `second-brain`

Волны 0–4 завершены. Исходные замеры и последовательность работ ниже относятся к версии `34bd13b`. Ссылки на удалённые и перемещённые модули ведут к этой версии. Актуальные границы пакетов описаны в [следующем плане](backend-simplification-plan-v2.md) и проверяются [тестами архитектуры](../../tests/test_architecture.py). [План развития надёжности](../scion-reliability-plan.md) остаётся отдельным предложением.

Связанные документы: [план развития надёжности](../scion-reliability-plan.md) · [концепция продукта](../concept.md) · [дорожная карта](../../ROADMAP.md) · [архитектурные тесты](../../tests/test_architecture.py).

---

## 1. Исходное состояние кодовой базы

По результатам статического AST-анализа пакета `second_brain/` на `07.12.2026`:

| Метрика | Текущее значение | Проблема |
|---|---|---|
| Плоских `.py` файлов в корне `second_brain/` | **106** (`43 653` строки) + `71` веб-файл (`16 987` строк) | Нет доменных границ: любая правка требует искать контекст по сотне файлов. |
| Cross-module обращения к чужим `_`-приватным символам | **1 286** (`280` прямых импортов + `1 006` обращений `mod._x`) | Формально `0 SCC`, но модули жёстко склеены по внутренним деталям реализации. |
| Типизация функций (`1 460` всего) | **16,4%** с аннотациями; **2** `dataclass`, **0** `TypedDict` | «Суп из словарей»: в каждой сессии ИИ заново угадывает ключи `dict`. |
| Крупнейшие функции | `_tool_definitions` (`1 019`), `org_sync` (`889`), `work_suggestions` (`620`), `migrate_state` (`425`), `close_with_cascade` (`322`) | Высокий риск побочных эффектов и перерасход контекста при чтении. |
| Крупнейшие модули | [lifecycle.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/lifecycle.py) (`1 964`), [mcp_server.py](../../second_brain/mcp_server.py) (`1 561`), [teams.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/teams.py) (`1 492`) | Смешение нескольких обязанностей в одном файле. |
| Fan-out интерфейсов | [webserver.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/webserver.py) (`51`), [mcp_server.py](../../second_brain/mcp_server.py) (`41`), [__main__.py](../../second_brain/__main__.py) (`30`) | Три интерфейса напрямую зависят от десятков внутренних модулей вместо узких фасадов. |
| Миграционный код в рабочем ядре | **2 566** строк ([state_migrate.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/state_migrate.py) `1 328` + [state_migrate_clean.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/state_migrate_clean.py) `1 238`) | Одноразовая миграция формата `v0.3.0` держит десятки приватных зависимостей в основном пакете. |

**Главный вывод:** просто нарезать крупные файлы на ещё больше мелких в той же плоской папке — контрпродуктивно. Нужны **жёсткие границы (шлагбаумы в тестах), легализация публичного API ядра, явные типы контрактов и группировка в доменные подпакеты**.

---

## 2. Волна 0 (быстрая победа): судьба миграционного балласта (`−2 566` строк)

### Что показал аудит зависимостей

- [state_migrate_clean.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/state_migrate_clean.py) (`1 238` строк) импортируется **только** из [state_migrate.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/state_migrate.py).
- [state_migrate.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/state_migrate.py) (`1 328` строк) подключён только в [__main__.py](../../second_brain/__main__.py), [mcp_server.py](../../second_brain/mcp_server.py), навыке [.agents/skills/brain-vault/SKILL.md](../../.agents/skills/brain-vault/SKILL.md) и трёх тестовых файлах (`tests/test_direction_workspace.py`, `tests/test_state_store.py`, `tests/test_wave5_full_migration.py`).
- При этом именно эта пара модулей генерирует существенную долю грязных зависимостей (импортирует `28` и `19` внутренних модулей, включая массовые обращения к `teams._HISTORY`, `storage._parse_record` и т. д.).

### Решение владельца (`07.12.2026`)

Подтверждён **Вариант А (полное удаление)**: все живые хранилища переведены на чистый CommonMark `v0.3.0`, внешнего релиза со старым форматом скрытых `<!-- -->` JSON-комментариев не было.

- **Вариант А (утверждён — полное удаление):** удалить `state_migrate.py` и `state_migrate_clean.py`, убрать команду `migrate-state` из CLI, MCP, `brain-vault/SKILL.md` и миграционных тестов. Код разовой миграции навсегда сохранится в истории Git (коммит `715c8e0`), так что при экстренной необходимости старый vault всегда можно будет прогнать оттуда.
- **Попутная уборка в Волне 0:** провести ревизию остаточных веток чтения устаревших `<!-- json -->` комментариев в рабочих модулях (`people.py`, `teams.py`, `project_updates.py`, `gantt_core.py`, `okr_core.py`, `reports.py`) и удалить мёртвые ветки после проверки, что они больше не нужны.

---

## 3. Волна 1: Архитектурные «шлагбаумы» (ratchet-тесты)

Прежде чем рефакторить код, нужно гарантировать, что ни одна будущая сессия ИИ не вернёт антипаттерны обратно. Расширяем [tests/test_architecture.py](../../tests/test_architecture.py) механизмом «храповика» (метрики можно только уменьшать):

1. **Запрет новых cross-module обращений к `_`-приватным символам:** фиксируется компактный baseline-файл текущих исключений (или числовой потолок по модулям); любой новый `from .mod import _x` или `mod._x` валит тест.
2. **Потолок размера модулей и функций:**
   - для всех новых и уже очищенных модулей: файл `≤ 650` строк, функция `≤ 150` строк;
   - для текущих крупных файлов и функций (вроде `lifecycle.py`, `org_sync()`, `work_suggestions()`) фиксируется персональный потолок не выше их текущего размера — чтобы ни одна правка не дописывала новые блоки в существующий монолит.
3. **Запрет обратных зависимостей слоёв:** помимо `0 SCC` и `storage -> {fs_ops}`, доменные модули не имеют права импортировать интерфейсные модули (`webserver`, `mcp_*`, `*_cli`, `__main__`).
4. **Закрепление правил в [AGENTS.md](../../AGENTS.md):** явное требование типизировать новые публичные функции и не обращаться к чужим `_`-приватным символам.

---

## 4. Волна 2: Легализация публичного API ядра и типизация контрактов

### 4.1. Сжигание >60% приватных обращений за один проход

Анализ показал, что **`439` из `1 286` приватных обращений** приходятся на один [storage.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/storage.py) — причём `367` из них вызывают всего **пять базовых примитивов**, которые по факту уже являются общим API пакета:
- `_inside` (`118` вызовов) → `inside_vault`
- `_parse_record` (`89` вызовов) → `parse_record`
- `_write_lock` (`70` вызовов) → `write_lock`
- `_vault_lock` (`67` вызовов) → `vault_lock`
- `_patch_header` (`23` вызова) → `patch_header`

Аналогичный короткий проход по топ-5 модулям (`people.py`, `teams.py`, `okr_core.py`, `inbox_core.py`, `project_updates.py`) переводит их общеиспользуемые примитивы в явные публичные функции/константы и разом закрывает основную массу нарушений инкапсуляции.

### 4.2. Замена «супа из словарей» на явные типы (`types.py`)

1. Создать Layer-0 модуль `second_brain/types.py` (`0` внутренних импортов, только `typing` / `dataclasses` из stdlib).
2. Описать `8–12` ключевых контрактов через `TypedDict` / `dataclass` и `Literal`:
   - `Record`, `DirectionRecord`, `ProjectRecord`, `TaskRecord`;
   - `Citation`, `EvidenceRef`, `SearchHit`, `SearchScope`, `HistoryMode`;
   - `Resolution`, `PrivacyMode`, `StateDocument`, `PlanRow`.
   *(Выбор `TypedDict` для JSON/record-структур особенно удобен тем, что не ломает существующую JSON-сериализацию и тесты, но даёт 100% автодополнение и проверку ключей.)*
3. Подключить статическую проверку типов (`pyright` или `mypy` как dev-инструмент, с сохранением zero runtime dependencies) и довести покрытие публичных функций ядра с `16,4%` до `≥ 80%`.

---

## 5. Волна 3: Декомпозиция функций-комбайнов и монолитных модулей

Каждая декомпозиция выполняется отдельным маленьким шагом под защитой всех существующих тестов (`703` Python + `111` Node.js) без изменения внешнего поведения:

1. **[lifecycle.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/lifecycle.py) (`1 964` строки)** → разбить по четырём чётким сценариям:
   - создание карточек (`create`);
   - переименование, перенос и перепривязка ссылок (`rename_move`);
   - архивация и удаление (`archive_delete`);
   - повышение сущностей (`promote`).
2. **[mcp_schemas.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/mcp_schemas.py) (`_tool_definitions`: `1 019` строк)** → разбить описания инструментов по доменам (поиск/обзор, записи, входящие, люди, планирование/OKR, отчёты) либо вынести статические JSON-схемы в компактные модули данных.
3. **[org_sync.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/org_sync.py) (`org_sync()`: `889` строк)** → разделить на чистые этапы: парсинг и нормализация источника → расчёт диффа сущностей → проверка инвариантов/конфликтов → транзакционная публикация.
4. **[direction_analytics.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/direction_analytics.py) (`work_suggestions()`: `620` строк)** → вынести в отдельные чистые функции: построение IDF и исключений области плана, извлечение стемов/субъектов, скоринг кандидатов, форматирование ответа.
5. **[inbox_chunks.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/inbox_chunks.py) (`prepare_chunk` `303`, `apply_chunk` `259`) и [cascade_close.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/cascade_close.py) (`322`)** → отделить расчёт плана изменений (чистая функция) от проверки ревизий и записи.

---

## 6. Волна 4: Доменные подпакеты и тонкие фасады для интерфейсов

После того как приватные вызовы вычищены, а монолиты разделены, переводим плоскую папку `second_brain/` (`106` файлов) в ясную доменную структуру:

```text
second_brain/
  core/        # fs_ops, types, text_utils, markdown_sections, entry_matcher,
               # storage, state_store, plan_transaction, citations, evidence, link_sections, archive_reader, brief
               # (+ в дальнейшем: op_log, draft_layer, state_sync)
  search/      # search_index, search_sections, search, query, relation_map
  vault/       # workspace, lifecycle/*, vault_check, check_*, attention, refresh, history_archive, skills_install
  inbox/       # inbox_core, inbox, inbox_chunks, inbox_activity, inbox_archive, capture, extract_text, routing, batch
  people/      # people, teams, org_graph, org_sync, refresh_people
  projects/    # project_*, direction_overview, direction_analytics, cascade_close, refresh_projects
  planning/    # plan_*, planning, cycles, cycle_snapshots, dependencies, schedule, gantt_*, offplan_gantt, refresh_planning
  okr/         # okr_*, okr
  reports/     # reports, report_defaults, report_sources, weekly_evidence, weekly_report
  interfaces/
    cli/       # __main__, *_cli (все 9 CLI-адаптеров в одном месте)
    mcp/       # mcp_server, mcp_planning, mcp_schemas/*, mcp_compact, mcp_extensions
    web/       # webserver, work_control, web_language, guide_web, okr_web, report_web + web/
```

### Ключевые правила переезда

- **Один домен — один коммит:** переносим по одному подпакету за раз (сначала `interfaces/cli`, затем `reports`, `okr`, `people`, `inbox`, `search`, `projects`, `planning`, `vault`, `core`), прогоняя весь набор тестов после каждого переноса.
- **Тонкие фасады (`api.py` / `__init__.py` домена):** [webserver.py](https://github.com/slava8519/silver-system/blob/34bd13ba958ed87b8a549feb6cd17b15eef7f9ed/second_brain/webserver.py), [mcp_server.py](../../second_brain/mcp_server.py) и [__main__.py](../../second_brain/__main__.py) переводятся с прямых импортов 30–51 модуля на вызов публичных фасадов `8–10` доменов. Внутри `interfaces/*` остаётся только разбор аргументов, проверка прав/параметров и сериализация ответа.
- **Никакой ломки внешних точек входа:** `second-brain`, `second-brain-mcp` и `python3 -m second_brain` в [pyproject.toml](../../pyproject.toml) сохраняют прежний контракт полностью.

---

## 7. Матрица оркестрации по моделям (`swarm` / `/teamwork`)

### Техническая особенность запуска

- Обычный `invoke_subagent` поддерживает только общие классы (`inherit`, `flash_lite`, `flash`, `pro`) и **не** позволяет адресно выбирать конкретную модель и уровень размышлений.
- Для точного назначения `Gemini 4 Neon (XHigh)` и `Gemini 4 Carbon (High)` координатор должен запускать воркеров через **нативный рой (`swarm` / `/teamwork`)**, где доступны явные имена моделей (`gemini-4-neon-xhigh`, `gemini-4-carbon-high`) и режим изолированных рабочих копий (`workspace: "share"`).
- **Правило последовательности:** волны `0 → 1 → 2 → 3 → 4` выполняются **строго последовательно** с коммитом и шлюзом приёмки после каждой волны (параллельный запуск разных волн приведёт к конфликтам по всему репозиторию). Параллелить безопасно только независимые файлы внутри Волны 3 (`workspace: "share"`) и read-only ревьюера.

### Назначение моделей по волнам

| Волна / подволна | Роль воркера | Рекомендуемая модель | Режим выполнения | Шлюз приёмки (gate) |
|---|---|---|---|---|
| **Волна 0** (удаление `state_migrate*` + ревизия мёртвых веток) | `cleanup` | **Gemini 4 Neon (XHigh)** | Последовательно (`inherit`) | `unittest` + `node --test` + `0` битых ссылок |
| **Волна 1** (шлагбаумы в `test_architecture.py` + правила в `AGENTS.md`) | `arch-guards` | **Gemini 4 Neon (XHigh)** | Последовательно (`inherit`) | `test_architecture.py` зелёный на baseline и ловит новое нарушение |
| **Волна 2.1** (публичный API `storage.py` и массовая замена сотен `_`-вызовов) | `api-migrator` | **Gemini 4 Carbon (High)** | Последовательно (`inherit`) | Счётчик `_`-обращений снижен `≥ 60%`, все тесты зелёные |
| **Волна 2.2** (контракты `types.py` — `TypedDict`/`dataclass` и типизация ядра) | `types-architect` | **Gemini 4 Neon (XHigh)** | Последовательно (`inherit`) | `0 SCC`, `types.py` в Layer 0, проверка типов зелёная |
| **Волна 3а** (декомпозиция `lifecycle.py`, `org_sync.py`, `direction_analytics.py`, `inbox_chunks.py`, `cascade_close.py`) | `decomp-*` | **Gemini 4 Neon (XHigh)** | Независимые модули параллельно (`workspace: "share"`), слияние координатором по одному | Функции в рамках потолка, семантика и все тесты сохранены |
| **Волна 3б** (разбиение 1 019-строчной `_tool_definitions()` в `mcp_schemas.py`) | `schema-split` | **Gemini 4 Carbon (High)** | Параллельно с 3а (`workspace: "share"`) | Идентичный JSON-контракт всех 21 MCP-инструментов |
| **Волна 4** (переезд `106` файлов в подпакеты, обновление всех импортов и сведение к фасадам) | `pkg-migrator` | **Gemini 4 Carbon (High)** | Последовательно, по одному домену за коммит (`inherit`) | `0 SCC`, fan-out интерфейсов `≤ 12`, CLI/MCP smoke + все тесты |
| **Контрольная приёмка** (ревью диффа, приватности `People/` и инвариантов после крупных волн) | `reviewer` | **Gemini 4 Neon (XHigh)** | Read-only (`inherit`) | Нет скрытых регрессий и нарушений границ |

---

## 8. Целевые метрики результата

| Метрика | Сейчас | Цель после Волн 0–4 |
|---|---|---|
| Плоских `.py` в корне `second_brain/` | `106` | `≤ 5` (точки входа и служебный минимум) |
| Миграционный код `v0.3.0` в рабочем ядре | `2 566` строк | `0` строк |
| Cross-module обращения к `_`-приватным символам | `1 286` | `0` (под защитой `test_architecture.py`) |
| Функции с аннотациями типов (публичное ядро) | `16,4%` | `≥ 80%` + ключевые `TypedDict`/`dataclass` |
| Максимальная длина функции (вне таблиц данных) | `1 019` строк | `≤ 150` строк |
| Fan-out `webserver` / `mcp_server` / `__main__` | `51 / 41 / 30` | `≤ 12` доменных фасадов |
| Тесты (`unittest` + `node --test` + `0 SCC`) | `703 + 111` зелёных | `100%` зелёные после каждой волны |

---

## 9. Зафиксированные решения и предусловие старта

1. **Судьба `state_migrate.py` + `state_migrate_clean.py` — подтверждено владельцем (`07.12.2026`):** **Вариант А (полное удаление)** из рабочего пакета, CLI, MCP, навыка `brain-vault` и устаревших миграционных тестов (исторический код остаётся в Git на коммите `v0.3.0`).
2. **Выполнение.** Выделение доменов и перенос интерфейсов завершены в `3d6581e`. Действующие требования для новых изменений собраны в [CONTRIBUTING.md](../../CONTRIBUTING.md#code-quality-checks).
