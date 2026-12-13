---
name: brain-person
description: Найти или создать карточку человека во втором мозге, объединить дубликаты, показать подтверждённые роли, источники и историю. Вести группы людей и состав команды, выбрать или показать свою карточку и свою команду.
---

Для выбранного хранилища используй только разрешённые инструменты `second-brain-gateway` с учётом префикса клиента. Прямой `second-brain` допустим в отдельной установке без шлюза, CLI — только в явно автономном режиме. При отказе останови затронутую операцию, назови причину и [безопасный следующий шаг](../brain-gateway/SKILL.md#пауза-или-отказ). Не обходи запрет. При неизвестном исходе записи сверь результат по ID и ревизии без автоматического повтора.

Для чтения используй `people_read`, для изменений — `people_manage`. Команда для автономной установки — `second-brain --vault "$VAULT" ...` или `python3 -m second_brain --vault "$VAULT" ...`, если `second-brain` не в `PATH`.

- **Жёсткий барьер приватности `People/`:** **никогда** не читай файлы `People/*.md`, `People/Directory/*.md`, `People/Groups/*.md` и `Settings/Owner.md` напрямую через `read_file`, `cat`, `grep` или `rg` — даже в CLI-режиме всегда иди только через `people_read` / `second-brain people` / `person` / `person-review` / `owner-context` / `org-tree` / `org-chain`.
- Для «кто я в этом хранилище?» или «кто в моей команде?» используй Turn-0 якорь `Active Vault Owner Context` из инструкций MCP (или `vault_overview(mode="attention").ownerAnchor`), а для полного списка и ссылок на строки — `people_read(action="owner_context", limit=20)`.
- Для создания человека, ведения групп и выбора своей карточки/команды открой [команды людей, групп и владельца](references/teams.md).
- Для иерархической оргструктуры компании (`org_tree`, `org_chain`), справочника `People/Directory/`, точечного обновления (`team_update`, `person_update`) и массовой транзакционной синхронизации (`org_sync`) открой [оргструктуру и массовый синк](references/org-structure.md).
- Для сверки истории общих фактов у всех людей используй [общий проход по ваулту](../brain-vault/SKILL.md#обнови-все-сводки-и-истории).

## Поиск, факты, сверка и исправления

- **Найти человека или отдел:** `people_read(action="list", match="имя", limit=10)` (доступны фильтры `direction=ID`, `team_id=ID`, `subtree=true`, `placement="root"|"directory"|"all"`, `status="active"|"inactive"|"all"`, `leads_only=true`; `match` ищет по ФИО, алиасам, должности, фокусу, контактам и подразделению; CLI: `people --match "имя" --limit 10`). Для группы используй `people_read(action="teams")` и `team_show`. При совпадении имён проверь ID и явный состав. Обычный поиск по текстам не используй для подбора профиля.
- **Показать факты и ревизию:** `people_read(action="show", id=ID, limit=10)` (фильтр `direction=ID`, следующая страница — `offset`, история прежних формулировок — `history=true`). CLI: `person ID --limit 10`.
- **Граница личного и общего:** по умолчанию открываются и используются только `shared` факты. Передавай `personal=true` (`--personal`) ТОЛЬКО в явно запрошенном личном контексте этого человека и никогда не выноси личные сведения в общие сводки и отчёты.
- **Пакет к перф-ревью или 1:1 (`review_packet`):** вызови `people_read(action="review_packet", id=ID, start="YYYY-MM-DD", end="YYYY-MM-DD", personal=false)` — за один вызов собираются датированные и недатированные (`undatedFacts`) факты карточки с определением даты по цитате или `Sources/Arrivals/`, связанные проекты и задачи (с их КР), а также события влияния в `Directions/` и `Archive/DirectionHistory/` (по общему `sourceId` или явному упоминанию имени/алиаса). По умолчанию `personal=false` строго исключает личные заметки; передавай `personal=true` только по прямому запросу владельца.
- **Сверить цитату с оригиналом:** `people_read(action="evidence", id=ID, fact_id=FACT_ID)` (добавь `personal=true` только при явном личном запросе; CLI: `evidence ID FACT_ID`). Приведи текущую формулировку и отдельно исходную цитату, если они различаются.
- **Уточнить формулировку:** `people_manage(action="correct", id=ID, fact_id=FACT_ID, revision=REV, text="новая формулировка")` (CLI: `person-correct ID FACT_ID --revision REV --text "..."`). При конфликте ревизий перечитай карточку (`show`) и сверь правку.
- **Объединить дубликаты карточки человека (MCP):** проверь предпросмотр `record_lifecycle(action="merge_people", keep_id=KEEP_ID, merge_id=MERGE_ID, keep_revision=KEEP_REV, merge_revision=MERGE_REV, dry_run=true)`, подтверди у владельца и примени с `dry_run=false`. Переносятся уникальные факты, история версий, алиасы, обновляются группы, `Settings/Owner.md` и квитанции `Sources/Processed`, а дубликат архивируется.
