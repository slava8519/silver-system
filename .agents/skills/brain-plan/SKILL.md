---
name: brain-plan
description: Задачи, планы, Гант, OKR. Готовность, веса, метрики, месяц сдачи, отчёт, сроки, ручные правки и закрытие циклов.
---

Выполняй команды через `second-brain --vault "$VAULT" --json` (либо `python3 -m second_brain --vault "$VAULT" --json`). При отказе остановись; Markdown и состояние вручную не правь. Смысл реплик и оценок интерпретирует агент; ядро проверяет ссылки, `literal_span`, `date_basis`, `workEventId`/`sources`, `period`, `entryKind`, статусы (`unknown`) и защиту ручных записей.

По подтверждённому объекту (`task`, `plan`, `objective`, `key_result`, `gantt_group` по `cardId` карточки с `stored: true`) до расчёта или изменения выполни [подбор ситуативных навыков](../brain-personalize/references/context-skills.md) (`answer`, `analyze`, `prepare`, `create`, `change`). Для задачи в нескольких планах подбирай по задаче; в закрытом плане действует снимок, текущие методики историю не меняют; перед зависимой записью проверь `verify`.

Шаблоны `--stdin` (`personalization context`): `candidates` — `{"target":{"kind":"task","id":"ID"},"operation":"change","audience":"owner","purpose":"owner"}`; `resolve` — +`"revision":"<64-hex>"` и словарь `"votes":{}`. При ошибке схемы (`invalid_fields`, `invalid_decisions`), `rc!=0` или `conflict`/`uncertain`/`needs_review`/`damaged`/`over_budget` **не пиши** (исправь JSON или спроси владельца; при `none`/`disabled` продолжай).

## Как пересчитать OKR

Начни с `okr-progress --details calculation --match "Название плана" --limit 30` (или по ID; `--as-of YYYY-MM-DD` берёт срез `min(as_of, today)`; при неоднозначности `plan-list`). При `truncated` продолжай с ID плана и `--offset` по `nextOffset`, сохраняя отбор. Сверь `planId`, `status` (`draft|active|closed`), `period`, `historical`, `closedAt`, `hierarchyRecorded`; закрытый период оценивай по снимку.

Различай `summary`, вклады по `effectiveWeight`, `progress.readinessBasis` (на метрических КР без `workEstimate`), готовность, факт сдачи, срок и пороги (`met`, `criteriaMet`). Цитаты проверяй через `read`/`read-batch` по `source.line`. Подробнее — в [справке планов](references/plans.md#расчёт-okr-и-актуализация-ганта) и [основании готовности](references/okr-progress.md#как-рассчитана-готовность).

## Другие операции

- [Планы, `draft|active|closed`, `period`, `plan-activate`, `plan-rename`, `plan-delete`](references/plans.md). Число задач даёт `plan-summary`.
- [Инициативы и метрики](references/gantt.md#инициативы-и-метрики), [тип `krKind` (`monthly_metric`/`quarterly_metric`/`deadline`) и срок](references/gantt.md#срок-цели-или-кр), [отчёт и `?draft=1`](references/gantt.md#помесячный-отчёт) через `gantt-report ПЛАН`.
- [Срок, прогноз и история](references/schedule.md#как-изменить-дату), [зависимости](references/dependencies.md), [Гант и правки](references/gantt.md), [закрытие, `plan-carryover`, `ops undo`](references/cycles.md).
- [Оценка готовности](references/readiness-estimates.md), [цели, `okr-create`, `okr-move`, `okr-order`, `okr-delete`](references/okr.md), [критерии, `okr-weights`, `--display-note`](references/okr-progress.md). Формальный булев критерий «Цель: Да» для `deadline`-КР запрещён.
- [Самостоятельный КР](references/gantt.md#кр-вне-плана) по его ID без `--plan`. В разных планах используй одну карточку работы.
- [Моя команда](../brain-person/references/teams.md) через `owner-context`, [все сводки и истории](../brain-vault/SKILL.md#обнови-все-сводки-и-истории).

## Как актуализировать Гант

Сверь разобранные Входящие, оригиналы, историю и ручные решения. Для [общего события](../brain-intake/references/queue.md#один-факт-и-несколько-проектов) проверь каждую работу, один ID учитывай раз во всех планах. По новому факту [обнови оценку с цитатой](references/readiness-estimates.md#записать-и-проверить) (`workEventId`, `sources`), даже после ручной оценки. Без новых фактов сохрани значения и не запрашивай даты; спрашивай лишь при противоречии или решении владельца. Про ревизии, `--owner-confirmed --reason`, предпросмотр и каскад см. в [справке планов](references/plans.md#расчёт-okr-и-актуализация-ганта) и [закрытии циклов](references/cycles.md#приёмка-отмена-и-каскадное-закрытие).
