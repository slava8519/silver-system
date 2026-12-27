---
name: brain-plan
description: Задачи, планы, Гант, OKR. Готовность, веса, метрики, месяц сдачи, отчёт, сроки, ручные правки и закрытие циклов.
---

Выполняй команды через `second-brain --vault "$VAULT" --json` (либо `python3 -m second_brain --vault "$VAULT" --json`). При отказе остановись; Markdown и состояние вручную не правь. Смысл реплик и оценок интерпретирует агент; ядро проверяет ссылки, `literal_span`, `date_basis`, `workEventId`/`sources`, `period`, `entryKind`, статусы (`unknown`) и защиту ручных/фактических записей.

По подтверждённому целевому объекту (`task`, `plan`, `objective`, `key_result`, или `gantt_group` по `cardId` сохранённой карточки с `stored: true`) до расчёта или подготовки изменения выполни [подбор ситуативных навыков](../brain-personalize/references/context-skills.md) (`answer`, `analyze`, `prepare`, `create` или `change` по поручению). Для задачи в нескольких планах подбирай по самой задаче; в закрытом плане действует снимок, текущие методики историю не меняют; перед зависимой записью проверь `verify`.

Шаблоны `--stdin` (`personalization context`): `candidates` — `{"target":{"kind":"task","id":"ID"},"operation":"change","audience":"owner","purpose":"owner"}`; `resolve` — +`"revision":"<64-hex>"` и словарь `"votes":{}` (не массив). При ошибке схемы (`invalid_fields`, `invalid_decisions`), `rc!=0` или `conflict`/`uncertain`/`needs_review`/`damaged`/`over_budget` **не пиши** (исправь JSON или спроси владельца; при `none`/`disabled` продолжай штатно).

## Как пересчитать OKR

Начни с `okr-progress --details calculation --match "Полное название плана" --limit 30` (при известном ID `okr-progress ПЛАН --details calculation --limit 30`; при неоднозначности `plan-list --match "название"`). При `truncated` продолжай с ID плана и `--offset` по `nextOffset`, сохраняя отбор. Сверь `planId`, `historical`, `closedAt`, `hierarchyRecorded`; закрытый период оценивай по снимку.

Различай `summary`, вклады по `effectiveWeight`, `progress.readinessBasis`, готовность, факт сдачи, срок и пороги (`met`, `criteriaMet`). Цитаты проверяй через `read` или `read-batch` по `source.line`. Подробный порядок расчёта и оформления см. в [справке планов](references/plans.md#расчёт-okr-и-актуализация-ганта) и [основании готовности](references/okr-progress.md#как-рассчитана-готовность).

## Другие операции

- [Состав, перенос между планами, статусы, проекты и поиск](references/plans.md). Число задач даёт `plan-summary`.
- [Инициативы и метрики](references/gantt.md#инициативы-и-метрики), [месяц сдачи и перенос](references/gantt.md#срок-цели-или-кр), [отчёт](references/gantt.md#помесячный-отчёт) через `gantt-report ПЛАН`.
- [Срок, прогноз, другие даты и история](references/schedule.md#как-изменить-дату), [зависимости](references/dependencies.md), [Гант и ручные правки](references/gantt.md), [закрытие, каскад и ops undo](references/cycles.md).
- [Оценка готовности](references/readiness-estimates.md), [цели и КР](references/okr.md), [изменение весов, условий и участия](references/okr-progress.md).
- [История и сводка самостоятельного КР](references/gantt.md#кр-вне-плана) по его ID без `--plan`. В разных планах используй одну карточку работы.
- [Моя команда](../brain-person/references/teams.md) через `owner-context`, [все сводки и истории](../brain-vault/SKILL.md#обнови-все-сводки-и-истории).

## Как актуализировать Гант

Сверь разобранные Входящие, оригиналы, историю и ручные решения. Для [общего события](../brain-intake/references/queue.md#один-факт-и-несколько-проектов) проверь каждую работу, один ID учитывай один раз во всех планах. По новому подтверждённому результату [обнови оценку с цитатой](references/readiness-estimates.md#записать-и-проверить) (через `workEventId` и `sources`), даже после ручной оценки. Без новых фактов сохрани значения и не запрашивай статусы и даты; спрашивай лишь при существенном противоречии или необходимости решения владельца. Порядок ревизий, предпросмотра и каскада см. в [справке планов](references/plans.md#расчёт-okr-и-актуализация-ганта) и [закрытии циклов](references/cycles.md#приёмка-отмена-и-каскадное-закрытие).
