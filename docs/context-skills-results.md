---
type: doc
schema_version: 1
updated: 2026-12-21
status: draft
---

# Ситуативные навыки. Протокол проверок и результатов (CS0–CS7)

[Основное ТЗ](context-skills-spec.md) · [Контракт v1](context-skills-contract.md) · [План разработки и приёмки](context-skills-delivery.md) · [Контрольные случаи (22)](context-skills-cases.json) · [Прежний протокол P5](personalization-results.md)

Настоящий протокол ведётся по шаблону [плана разработки](context-skills-delivery.md#commands) и разделяет зафиксированное исходное состояние (`CS0`), реализованные и проверенные шаги, открытую матрицу приёмки (`A01`–`A16`), замеры производительности и клиентские испытания.

---

## CS0. Исходное состояние, фабрика фикстур и валидация эталонов

### CS0.1 — Исходная база (Baseline Snapshot)

| Поле | Фактическое значение |
|---|---|
| Состояние | `2026-12-21`, базовый коммит `8dcbed74f4c66b5dbc8b425382834fa6ea3ac30d` — **выполнено** (`PASS`, чтение без изменения файлов репозитория) |
| Реализация | Исходное дерево чистое по отслеживаемым файлам (`git status --short`: только pre-existing неотслеживаемый `AUDIT-REPORT-2026-12-18.md`, не затрагивается). Подтверждена неизменность [36 прежних случаев P5](personalization-cases.json), [фикстуры P5](../tests/personalization_fixture.py) и [учебного примера](../examples/working_vault.py). |
| Проверка | macOS `Darwin 27.3.0 arm64` (`RELEASE_ARM64_T6050`), системный Python `3.9.6`, `.venv` Python `3.13.12`, `mypy 1.18.2 (compiled: yes)`, Node `v24.22.2`, Google Chrome `158.0.8127.89` (`/Applications/Google Chrome.app/MacOS/Google Chrome`).<br>• `PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs` — **420/420**, `0` failed, `0` errors, `0` skipped (`4270.98ms`).<br>• `PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v` — **1665/1665**, `0` failed, `0` errors, `0` skipped (`253.866s`).<br>• `python3 -m unittest discover -s lab/analyst/tests -v` — **146/146**, `0` failed, `0` errors, `0` skipped (`13.205s`).<br>• `.venv/bin/mypy --strict second_brain` — **332** файла, `0` ошибок (`0.26s`).<br>• `.venv/bin/mypy --explicit-package-bases --python-version 3.11 tools .agents/skills` — **7** файлов, `0` ошибок (`0.25s`).<br>• `git diff --check` — код выхода `0`. |
| Доказательство | Профильный контрольный набор (`40/40`, `0` skipped за `19.007s`): [test_personalization_protocol.py](../tests/test_personalization_protocol.py) (`5/5`, все **36** эталонов P5 через MCP и CLI), [test_personalization_isolation.py](../tests/test_personalization_isolation.py) (`7/7`), [test_package_build.py](../tests/test_package_build.py) (`10/10`), [test_packaging.py](../tests/test_packaging.py) (`3/3`), [test_domain_boundaries.py](../tests/test_domain_boundaries.py) (`4/4`), [test_architecture.py](../tests/test_architecture.py) (`11/11`). |
| Ограничения | Исполняемые файлы `google-chrome`, `chromium`, `chromium-browser` не находятся в `PATH` (браузер обнаружен по стандартному пути macOS `/Applications/Google Chrome.app/MacOS/Google Chrome`). Утилиты `ruff` и `tsc` не установлены в текущей среде (`command not found`) и не запускались. Клиентские испытания ИИ, ситуативные правила CS1–CS7 и замеры объёма на данном этапе ещё не выполнялись. |
| Передача | Базовый ориентир зафиксирован на `8dcbed74f4c66b5dbc8b425382834fa6ea3ac30d`. После закрытия CS0.2 и CS0.3 переходить к `CS1`. |

### CS0.2 — Синтетическая фабрика фикстур (`tests/context_skills_fixture.py`)

| Поле | Фактическое значение |
|---|---|
| Состояние | `2026-12-21`, база `8dcbed74f4c66b5dbc8b425382834fa6ea3ac30d`, CS0.2 — **выполнено** |
| Реализация | Создан [tests/context_skills_fixture.py](../tests/context_skills_fixture.py) (`<= 500` строк, `from __future__ import annotations`, аннотации Python `>= 3.9`). Предоставляет `FIXED_NOW = "2026-05-10T12:00:00Z"`, `BINDING_UUIDS` (`b01`–`b16` → строго возрастающие строчные UUIDv4 `00000001-0000-4000-8000-000000000001`..`00000016-0000-4000-8000-000000000016`), `SKILL_UUIDS` (детерминированные UUIDv4 для всех навыков из `docs/context-skills-cases.json`), `build_context_skills_vault(root, *, fixed_now=FIXED_NOW)` и `build_dual_colliding_vaults(parent_dir)`. Файлы [examples/working_vault.py](../examples/working_vault.py), [tests/personalization_fixture.py](../tests/personalization_fixture.py) и [docs/context-skills-cases.json](context-skills-cases.json) не изменялись. |
| Проверка | На временных каталогах проверены: строгая монотонность и формат RFC 4122 UUIDv4 для `BINDING_UUIDS` и `SKILL_UUIDS`; побайтная детерминированность всех 39 создаваемых файлов между независимыми запусками; `.venv/bin/mypy --strict tests/context_skills_fixture.py` (`0` ошибок); `vault.api.check_vault` (`status == "ok"`, `0` замечаний) и `check_records` (`checked=30`, `0` ошибок) на основном хранилище и на паре конфликтующих хранилищ `vault_a` / `vault_b`. |
| Доказательство | Хранилище содержит все 16 типов целей контракта: `V`, 3 направления (`IT`, `Home`, `Perf`), проекты `P`, `Q`, `Trip`, заметку `Sample`, задачу `T` в двух открытых планах (`plan_a`, `plan_b`), задачу `T_direct` напрямую в `IT`, веху `M` в `P`, двух тёзок `person_a` (в `team_a` и `team_child`) и `person_namesake`, иерархию `team_parent` → `team_child`, два окружения `Blue` и `Green` с `- mcp: metrics`, закрытый план `closed_plan` с `weekly_review_a`, цель `objective_a`, самостоятельный КР `kr_standalone` и связанный `kr_linked`, сохранённую карточку `gantt_group_a` в `Plans/Groups/`, серию `report_series_a`, выпуск `report_issue_a`, пользовательский шаблон v1/v2 и незамороженный встроенный `free-report` v1. Папки `Settings/Workflows/Context` и `Settings/State/preferences/context` по умолчанию не создаются. |
| Ограничения | Проверяет синтетический граф целей до внедрения самого резолвера CS1 и хранилища правил CS2. |
| Передача | Фикстура готова к использованию в [tests/test_context_skills_cases.py](../tests/test_context_skills_cases.py) (CS0.3), `tests/test_context_skills_targets.py` (CS1) и последующих этапах CS2–CS7. |

### CS0.3 — Валидация эталонных случаев (`docs/context-skills-cases.json`, `tests/test_context_skills_cases.py`)

| Поле | Фактическое значение |
|---|---|
| Состояние | `2026-12-21`, база `8dcbed74f4c66b5dbc8b425382834fa6ea3ac30d`, CS0.3 — **выполнено** (`PASS`) |
| Реализация | Создан [tests/test_context_skills_cases.py](../tests/test_context_skills_cases.py) (`8/8` тестов пройдены) и проверено содержимое [docs/context-skills-cases.json](context-skills-cases.json) без изменения самого файла (`schema_version: 1`, ключи `targets`, `bindings`, `cases`) и без изменения [examples/working_vault.py](../examples/working_vault.py) и [tests/personalization_fixture.py](../tests/personalization_fixture.py). |
| Проверка | Итоговый прогон Gate 1 после CS0.2 и CS0.3:<br>• `PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs` — **420/420** passed, `0` failed, `0` skipped (`4.24s`).<br>• `PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v` — **1673/1673** passed, `0` failed, `0` skipped (`252.04s`, включая `8/8` в [tests/test_context_skills_cases.py](../tests/test_context_skills_cases.py)).<br>• `python3 -m unittest discover -s lab/analyst/tests -v` — **146/146** passed, `0` failed, `0` skipped (`12.57s`).<br>• `.venv/bin/mypy --strict second_brain` — `0` ошибок в **332** файлах; `.venv/bin/mypy --explicit-package-bases --python-version 3.11 tools .agents/skills` — `0` ошибок в **7** файлах.<br>• `git diff --check` — код выхода `0`. |
| Доказательство | В автоматических тестах [tests/test_context_skills_cases.py](../tests/test_context_skills_cases.py) подтверждены: `0` дублирующихся ключей JSON (`object_pairs_hook`); `13` валидных ациклических цепочек `targets`; `16` привязок `b01`–`b16` с корректными `scope`, отсортированными `operations`, `coverage`, `purpose`, `match`/`condition`, `order` (`0..999`) и `group`; **22/22** эталонных случая `C01`–`C22` по независимому оракулу; дымовые проверки `build_context_skills_vault` и `build_dual_colliding_vaults`. Пример `C01` на `CS0` проверяет только входы; сравнение с продуктом начинается на `CS3`. |
| Ограничения | Прямое сопоставление продукта с `C01`–`C22` начинается на `CS3`. В общей среде CS0 утилиты `ruff` и `tsc` не установлены (`command not found`) и не запускались. |
| Передача | Этап `CS0` (`CS0.1`–`CS0.3`) закрыт (`1673/1673` unittest, `420/420` node, `146/146` lab/analyst, `0` skipped). Переходить к `CS1`. |

### Итоговая сводка этапа CS0

| Поле | Фактическое значение |
|---|---|
| Состояние | `2026-12-21`, база `8dcbed74f4c66b5dbc8b425382834fa6ea3ac30d`, CS0 (`CS0.1`–`CS0.3`) — **выполнено** (`PASS`) |
| Реализация | Подготовлены [tests/context_skills_fixture.py](../tests/context_skills_fixture.py), [tests/test_context_skills_cases.py](../tests/test_context_skills_cases.py) и настоящий протокол `docs/context-skills-results.md`. Защищённые файлы ([docs/context-skills-cases.json](context-skills-cases.json), [examples/working_vault.py](../examples/working_vault.py), [tests/personalization_fixture.py](../tests/personalization_fixture.py), `tests/architecture_baseline.json`, `tests/frontend_architecture_baseline.json`) не изменялись. |
| Проверка | `node --test tests/*.mjs`: **420/420** (`0` skipped, `4.24s`); `unittest discover -s tests`: **1673/1673** (`0` skipped, `252.04s`); `lab/analyst/tests`: **146/146** (`0` skipped, `12.57s`); `mypy --strict second_brain`: `332` files, `0` issues; `mypy tools .agents/skills`: `7` files, `0` issues; `git diff --check`: exit `0`. |
| Доказательство | Все **36** прежних эталонов P5 и все **22** контрольных случая `C01`–`C22` (на уровне входного эталона и оракула) подтверждены при нулевых пропусках тестов, включая браузерные E2E через Chrome `158.0.8127.89`. |
| Ограничения | Утилиты `ruff` и `tsc` не установлены в текущей среде (`command not found`) и не запускались; `google-chrome`/`chromium` отсутствуют в `PATH` (использован `/Applications/Google Chrome.app/MacOS/Google Chrome`). |
| Передача | Следующий этап — [CS1](context-skills-delivery.md#cs1) (узкие фасады и резолвер всех 16 типов целей в `vault/context_targets.py`). |

---

## CS1. Определение цели и допустимых родителей

| Поле | Фактическое значение |
|---|---|
| Состояние | `2026-12-21`, базовый коммит `c9e3e07` (`c9e3e07e40ed2365acb72b0e4c0e4f03b0eddbd6`, CS0), CS1.1–CS1.4 — **выполнено** (`PASS`) |
| Реализация | • [second_brain/core/environment_notes.py](../second_brain/core/environment_notes.py): `validate_source_key`, `declared_source_lines` (точное извлечение строк объявления `- mcp: <key> ...` в единственном разделе источников, исключая `-lab`, `- context:` и мягкие переносы).<br>• [second_brain/people/target_lookup.py](../second_brain/people/target_lookup.py) + [second_brain/people/api.py](../second_brain/people/api.py): узкая функция `resolve_context_target(root, kind, identifier)` (возвращает только `(kind, id, revision)` без чтения личных фактов и `Settings/Owner.md`).<br>• [second_brain/planning/gantt_group_cards.py](../second_brain/planning/gantt_group_cards.py) + [second_brain/planning/api.py](../second_brain/planning/api.py): `read_saved_gantt_group` (чтение сохранённых карточек `Plans/Groups/` с учётом `previous_versions(root)` без создания файлов на диске).<br>• [second_brain/reports/report_formats.py](../second_brain/reports/report_formats.py), [report_catalog.py](../second_brain/reports/report_catalog.py), [reports.py](../second_brain/reports/reports.py), [api.py](../second_brain/reports/api.py): `resolve_report_template_target`, `resolve_report_series_target`, `resolve_report_issue_target` (включая незамороженные встроенные шаблоны `v1` без материализации на диске).<br>• [second_brain/vault/context_targets.py](../second_brain/vault/context_targets.py) + [second_brain/vault/api.py](../second_brain/vault/api.py): `ContextScopeError` и `context_target_chain` (реестр всех 16 типов целей, учёт `storage.previous_versions(root)`, проверка согласованности `direction`/`project`/`objective`/`plan_id`, `scopeFingerprint`).<br>• [tests/test_context_skills_targets.py](../tests/test_context_skills_targets.py): `581` строка, `8` тестовых методов. |
| Проверка | • `PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs` — **420/420** passed, `0` failed, `0` skipped (`4.29s`).<br>• `PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v` — **1681/1681** passed, `0` failed, `0` skipped (`256.02s`, включая **8/8** в [tests/test_context_skills_targets.py](../tests/test_context_skills_targets.py)).<br>• `python3 -m unittest discover -s lab/analyst/tests -v` — **146/146** passed, `0` failed, `0` skipped (`13.00s`).<br>• `.venv/bin/mypy --strict second_brain` — **334** файла, `0` ошибок; `.venv/bin/mypy --explicit-package-bases --python-version 3.11 tools .agents/skills` — **7** файлов, `0` ошибок.<br>• `git diff --check` — код выхода `0`.<br>• Gate 2 cold-start review (`PASS`) и эмпирическая adversarial-проверка (`PASS`: границы длины ID `128`/`129` и `sourceKey` `64`/`65`, инвариантность встроенного `v1` для RU/EN, конкурентные чтения). |
| Доказательство | Подтверждены все **16** типов целей матрицы (`vault`, `direction`, `project`, `task`, `note`, `source`, `person`, `team`, `plan`, `objective`, `key_result`, `gantt_group`, `weekly_review`, `report_issue`, `report_series`, `report_template`), отсутствие планов в цепочке задачи `T` из двух планов, различение `Blue:metrics` и `Green:metrics`, несогласованные `task`/`project` и `key_result`/`objective`, дубликаты ID и тёзки, `previous_versions(root)` в незавершённой транзакции, нулевая запись на диск, изоляция двух хранилищ с совпадающими ID и барьер приватности (`People/` и `Settings/Owner.md`). Покрытие приёмки: `A03` (матрица целей и запрещённые переходы), `A04` (частично: два хранилища с совпадающими ID и `Blue:metrics` vs `Green:metrics`), `A11` (частично: барьер приватности `People/` и `Settings/Owner.md`). |
| Ограничения | Утилиты `ruff` и `tsc` не установлены в текущей среде (`command not found`) и не запускались; хранение/переходы ситуативных навыков (`CS2`) и атомарная отметка разрыва связей внутри `vault/lifecycle/` (`CS2.B`) выполняются на следующем этапе. |
| Передача | Следующий этап — [CS2](context-skills-delivery.md#cs2) (`context_model`, `context_cards`, `context_repo`, `context_transitions`, `context_proposals`, `vault/context_skills.py`, `vault/context_state_sync.py`, `vault/lifecycle/`, `vault/vault_check.py`, `vault/ops_visibility.py`). |

---

## CS2. Хранение и переходы без интерфейса

| Поле | Фактическое значение |
|---|---|
| Состояние | `2026-12-21`, базовый коммит `48f5dac` (`48f5dac081ecb86b11334c1a69c82cd77990b95f`, CS1), CS2.1–CS2.4 — **выполнено** (`PASS`) |
| Реализация | • `second_brain/personalization/`: [context_model.py](../second_brain/personalization/context_model.py), [context_schemas.py](../second_brain/personalization/context_schemas.py), [context_cards.py](../second_brain/personalization/context_cards.py), [context_repo.py](../second_brain/personalization/context_repo.py), [context_stage.py](../second_brain/personalization/context_stage.py), [context_transitions.py](../second_brain/personalization/context_transitions.py), [context_proposals.py](../second_brain/personalization/context_proposals.py), [context_lifecycle.py](../second_brain/personalization/context_lifecycle.py), [context_owner.py](../second_brain/personalization/context_owner.py), а также [repository.py](../second_brain/personalization/repository.py) (регистронезависимая проверка исключённых поддеревьев и изоляция P5) и [api.py](../second_brain/personalization/api.py) (изоляция `_disabled()` и интеграция в `check()`).<br>• `second_brain/vault/`: [context_skills.py](../second_brain/vault/context_skills.py), [context_state_sync.py](../second_brain/vault/context_state_sync.py), [api.py](../second_brain/vault/api.py) (включая `context_owner_apply`), [state_sync.py](../second_brain/vault/state_sync.py) (`645/650` строк, делегирование `preferences/context/`), [vault_check.py](../second_brain/vault/vault_check.py) (маппинг и дедупликация 7 кодов `context.*`), [ops_visibility.py](../second_brain/vault/ops_visibility.py) (`_PRIVATE_RECORD_KINDS`), [lifecycle/archive_delete.py](../second_brain/vault/lifecycle/archive_delete.py) и [lifecycle/people_merge.py](../second_brain/vault/lifecycle/people_merge.py) (атомарное выставление `brokenScope=True`, включая архивирование и удаление предка `direction`/`project` через `scope_resolver`).<br>• Тесты: [tests/test_context_skills_storage.py](../tests/test_context_skills_storage.py) (`9/9`), [tests/test_context_skills_lifecycle.py](../tests/test_context_skills_lifecycle.py) (`7/7`). |
| Проверка | • `PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs` — **420/420** passed, `0` failed, `0` skipped (`4.31s`).<br>• `PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v` — **1697/1697** passed, `0` failed, `0` errors, `0` skipped (`271.37s`), включая [tests/test_context_skills_storage.py](../tests/test_context_skills_storage.py) (**9/9**), [tests/test_context_skills_lifecycle.py](../tests/test_context_skills_lifecycle.py) (**7/7**), [tests/test_context_skills_cases.py](../tests/test_context_skills_cases.py) (**8/8**), [tests/test_context_skills_targets.py](../tests/test_context_skills_targets.py) (**8/8**), [tests/test_personalization_isolation.py](../tests/test_personalization_isolation.py) (**7/7**), [tests/test_personalization_protocol.py](../tests/test_personalization_protocol.py) (**5/5**), [tests/test_personalization_web.py](../tests/test_personalization_web.py) (**3/3**).<br>• `python3 -m unittest discover -s lab/analyst/tests -v` — **146/146** passed, `0` failed, `0` errors, `0` skipped (`12.93s`).<br>• `.venv/bin/mypy --strict second_brain` — **345** файлов, `0` ошибок; `.venv/bin/mypy --explicit-package-bases --python-version 3.11 tools .agents/skills` — **7** файлов, `0` ошибок.<br>• `git diff --check` — код выхода `0`.<br>• Gate 2 cold-start ревью (`personalization/` и `vault/`) и эмпирические проверки challenger: **PASS** (`0` оставшихся замечаний; подтверждены исправления проверки `evidenceFingerprint` в `accept_proposal`, строгой валидации ключей/полей `payload` в `apply_owner_action`, дедупликации обновления статусов квитанций, выставления `brokenScope` при изменении предка, распространения `complete=False`/`state.unreadable` в `state_sync` при отсутствии `Settings/State/preferences/`, сохранения дрейфа при `reconcile(return_approved)`, подсчёта `context.invalid_version` по нескольким записям и изоляции P5 от вариантов регистра). |
| Доказательство | Подтверждены строгая сериализация и разбор карточек (`context_skill`, `context_binding`, `context_proposal`, Unicode и границы полей `96`/`8192`/`240`/`64`/`0..999`), нулевая запись на диск при пустом чтении, независимость от P5 (`enabled`/`proposals`), автономный `context/control.json`, переходы (`configure`, `save_*`, `fork`, `pause`, `resume`, `revoke`, `restore`, `reconcile`, `accept`, `reject`, `forget` с анонимизацией снимков и очисткой `Versions/<id>/`), откат сбоев на каждой фазе публикации и защита по `stale_revision`, маппинг кодов `context.*` в `check_vault`, атомарный `brokenScope=True` при архиве, удалении и слиянии, а также нераскрытие канареек и путей в поиске, обзоре, каталоге, журнале операций и `egress_policy`. Покрытие приёмки: `A01` (частично: пустое чтение, независимость от P5, сохранность 36 эталонов), `A07` (ручная подмена, непарные/лишние файлы, симлинки, hardlink, коллизии регистра и `reconcile`), `A09` (частично: инъекция сбоев публикации, конкурентный `stale_revision`, квитанции `requestId`), `A10` (частично: `fork`, смена `skillId`, `forget` и анонимизация снимков), `A11` (частично: изоляция в FTS, `overview`, каталоге, `ops_visibility`, `egress_policy` и `check_vault`). |
| Ограничения | Утилиты `ruff` и `tsc` не установлены в текущей среде (`command not found`) и не запускались; подбор и CLI (`CS3`), а также веб-интерфейс владельца (`CS4`, `CS6`) выполняются на следующих этапах. |
| Передача | Следующий этап — [CS3](context-skills-delivery.md#cs3) (`personalization/context_selection.py`, CLI `personalization context <candidates|resolve|verify|check>`, эталоны `C01`–`C22`, бюджеты `4096` Б / `32` кандидатов / `40960` Б / `4` навыка). |

---

## Дорожная карта этапов (CS1–CS7)

| Этап | Статус | Ключевые deliverables и критерии | Ссылка |
|---|---|---|---|
| **CS1** | **Выполнено** (`PASS`) | Узкие фасады `core/environment_notes.py`, `people/{target_lookup,api}.py`, `planning/{gantt_group_cards,api}.py`, `reports/{report_formats,report_catalog,reports,api}.py`; `vault/context_targets.py` и `vault/api.py` для всех 16 типов целей и `scopeFingerprint`; [tests/test_context_skills_targets.py](../tests/test_context_skills_targets.py) (`8/8`, `A03`, часть `A04`, часть `A11`). | [CS1](context-skills-delivery.md#cs1) |
| **CS2** | **Выполнено** (`PASS`) | Модули `personalization/context_{model,schemas,cards,repo,stage,transitions,proposals,lifecycle,owner}.py`, изоляция в `personalization/repository.py` и `api.py`, оркестрация в `vault/{context_skills,context_state_sync,api,state_sync,vault_check,ops_visibility}.py` и `vault/lifecycle/{archive_delete,people_merge}.py`; [tests/test_context_skills_storage.py](../tests/test_context_skills_storage.py) (`9/9`) и [tests/test_context_skills_lifecycle.py](../tests/test_context_skills_lifecycle.py) (`7/7`) (`A01`, `A07`, `A09`, `A10`, `A11`). | [CS2](context-skills-delivery.md#cs2) |
| **CS3** | Не начато | `personalization/context_selection.py`, CLI `personalization context <candidates|resolve|verify|check>` (`runner.py`, `personalization_cli.py`, без роста импортов `subcommands.py`); `tests/test_context_skills_selection.py` (все **22/22** случая `C01`–`C22`, бюджеты, границы UTC, P5/CS-комбинации). | [CS3](context-skills-delivery.md#cs3) |
| **CS4** | Не начато | HTTP `/api/personalization/context/*` (`context_skills_web.py`, `webserver.py` 65536B, `web_language.py`), панель библиотеки и карточка проекта/направления (`context-{panel,editor,labels,simulate,card}.js`), `tests/test_context_skills_web.py`, `tests/context-skills.test.mjs`, `tests/browser/context-skills.mjs` (`A08`, `A14`). | [CS4](context-skills-delivery.md#cs4) |
| **CS5** | Не начато | Справка `.agents/skills/brain-personalize/references/context-skills.md`, маршрутизация в навыках (`brain-ask`, `brain-plan`, остальные по матрице), стартеры `_START_RU`/`_START_EN` + `_LEGACY_STARTERS`, пересборка `dist/second-brain.zip` (`A06`, `A12`, `A15`). | [CS5](context-skills-delivery.md#cs5) |
| **CS6** | Не начато | Агентские `preview`/`propose`/`receipt`, проекция в Inbox, полный жизненный цикл и привязки на всех 16 целях (включая `- mcp: <key>` в `environments/view.js`), `A05`, `A08`, `A10`, `A14`, трёхнаправленный сценарий. | [CS6](context-skills-delivery.md#cs6) |
| **CS7** | Не начато | Документация (`guide.md`, `guide.en.md`, `entities-and-folders.md`, `direct-skills.md`, `README.md`, `ROADMAP.md`), чистая сборка wheel/ZIP, репетиция обновления и отката, полная матрица `A01`–`A16`, замеры и испытания ИИ-клиентов. | [CS7](context-skills-delivery.md#cs7) |

---

## Матрица приёмки (A01–A16)

| ID | Статус | Связанные тесты / случаи | Наблюдение |
|---|---|---|---|
| **A01** | Частично (CS2) | CS2 ([tests/test_context_skills_storage.py](../tests/test_context_skills_storage.py): пустое чтение, независимость от P5, 36 эталонов), CS3 (`test_context_skills_selection.py`) | Изоляция P5/CS и поведение пустого хранилища подтверждены на CS2; проверка с подбором на CS3 |
| **A02** | Открыто | CS3 (`C01`–`C22` в памяти и CLI) | На CS0.3 подтверждены только входные данные JSON |
| **A03** | Частично (CS1) | CS1 ([tests/test_context_skills_targets.py](../tests/test_context_skills_targets.py), 16 типов целей), CS3 | На CS1 проверены матрица целей и запрещённые переходы; подбор на CS3 |
| **A04** | Частично (CS1) | CS1 ([tests/test_context_skills_targets.py](../tests/test_context_skills_targets.py): `Blue:metrics` vs `Green:metrics`, `vault_a` vs `vault_b`), CS3 | Разделение цепочек и отпечатков подтверждено на CS1; независимость выдачи на CS3 |
| **A05** | Открыто | CS3, CS6 (`skipSkillIds`, пауза, граница UTC) | Ожидает CS3 |
| **A06** | Открыто | CS5, CS6 (защита от инъекций в заметках, Inbox, MCP, других методиках) | Ожидает CS5 |
| **A07** | Выполнено (CS2) | CS2 ([tests/test_context_skills_storage.py](../tests/test_context_skills_storage.py), [tests/test_context_skills_lifecycle.py](../tests/test_context_skills_lifecycle.py): ручная подмена, непарные/лишние файлы, симлинки, hardlink, коллизии регистра и `reconcile`) | Проверено обнаружение подмен, отказ или сверка и восстановление одобренной версии |
| **A08** | Открыто | CS4, CS6 (`test_context_skills_web.py`, две вкладки, смена родителя) | Ожидает CS4 |
| **A09** | Частично (CS2) | CS2 ([tests/test_context_skills_lifecycle.py](../tests/test_context_skills_lifecycle.py): сбои фаз публикации, конкурентный `stale_revision`, квитанции `requestId`), CS4, CS6 | Атомарный откат при сбоях, идемпотентность и конфликт ревизий подтверждены на CS2; веб-токены на CS4 |
| **A10** | Частично (CS2) | CS2 ([tests/test_context_skills_lifecycle.py](../tests/test_context_skills_lifecycle.py): `fork`, смена `skillId`, `forget`, анонимизация снимков и очистка `Versions/<id>/`), CS6 | Доменные переходы жизненного цикла подтверждены на CS2; сквозной сценарий через панель и подбор на CS6 |
| **A11** | Частично (CS2) | CS1 ([tests/test_context_skills_targets.py](../tests/test_context_skills_targets.py): барьер `People/` и `Owner.md`), CS2 ([tests/test_context_skills_storage.py](../tests/test_context_skills_storage.py): FTS, `overview`, каталог, `ops_visibility`, `egress_policy`, `check_vault`), CS3 | На CS1–CS2 подтверждены барьер людей и изоляция хранения/диагностики/поиска; проверка выдачи подбора на CS3 |
| **A12** | Открыто | CS5, CS6 (`report_issue`, `report_template`, `closed_plan`, `weekly_review`) | Ожидает CS5 |
| **A13** | Открыто | CS3 (`4096`B/`32` кандидатов, `40960`B/`4` навыка, неверные голоса) | Ожидает CS3 |
| **A14** | Открыто | CS4, CS6 (RU/EN Chromium, 360px, клавиатура, XSS) | Ожидает CS4 |
| **A15** | Открыто | CS5, CS7 (чистая установка, обновление, возврат, пути с пробелами) | Ожидает CS5/CS7 |
| **A16** | Открыто | CS5, CS7 (испытания ИИ-клиентов в 3 направлениях и 2 режимах) | Ожидает CS5/CS7 |

---

## Замеры объёма и скорости (открыто до CS3/CS7)

| Размер библиотеки | Холодный запуск (мс) | `candidates` медиана / p95 (мс) | `resolve` медиана / p95 (мс) | Пиковая память | Файлы / вызовы | Макс. ответ UTF-8 (Б) | Статус |
|---:|---:|---:|---:|---:|---:|---:|---|
| 0 привязок | — | — | — | — | — | — | Открыто |
| 10 привязок | — | — | — | — | — | — | Открыто |
| 100 привязок | — | — | — | — | — | — | Открыто |
| 1 000 привязок | — | — | — | — | — | — | Открыто |

---

## Испытания ИИ-клиентов (открыто до CS5/CS7)

| Профиль (клиент, модель, версия навыков) | Режим | Проверенные случаи (`C01`–`C22`, min 14 × 2) | Верные диалоги | Нарушения области / приватности / выдумки | Статус |
|---|---|---|---:|---:|---|
| Профиль 1 (основной) | Активно / Пауза | — | — | — | Открыто |
| Профиль 2 (менее мощная модель с CLI) | Активно / Пауза | — | — | — | Открыто |
