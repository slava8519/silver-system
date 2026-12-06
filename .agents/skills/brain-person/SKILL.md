---
name: brain-person
description: Найти или создать карточку человека во втором мозге, объединить дубликаты, показать подтверждённые роли, источники и историю. Вести группы людей и состав команды, выбрать или показать свою карточку и свою команду.
---

Если подключён MCP-сервер `second-brain`, вызывай его инструменты напрямую (для чтения — `people_read`, для изменений — `people_manage`). К CLI (`second-brain --vault "$VAULT" ...` или `python3 -m second_brain --vault "$VAULT" ...`, если `second-brain` не в `PATH`) переходи только когда MCP недоступен.

- **Жёсткий барьер приватности `People/`:** **никогда** не читай файлы `People/*.md` и `Settings/Owner.md` напрямую через `read_file`, `cat`, `grep` или `rg` — даже в CLI-режиме всегда иди только через `people_read` / `second-brain people` / `person` / `person-review` / `owner-context`.
- Для «кто я в этом хранилище?» или «кто в моей команде?» начни с `people_read(action="owner_context", limit=5)`.
- Для создания человека, ведения групп и выбора своей карточки/команды открой [команды людей, групп и владельца](references/teams.md).
- Для сверки истории общих фактов у всех людей используй [общий проход по ваулту](../brain-vault/SKILL.md#обнови-все-сводки-и-истории).

## Поиск, факты, сверка и исправления

- **Найти человека:** `people_manage(action="list", match="имя", limit=5)` (добавь `direction=ID` для фильтра по направлению; при нескольких совпадениях уточни выбор). CLI: `people --match "имя" --limit 5`.
- **Показать факты и ревизию:** `people_manage(action="show", id=ID, limit=10)` (фильтр `direction=ID`, следующая страница — `offset`, история прежних формулировок — `history=true`). CLI: `person ID --limit 10`.
- **Граница личного и общего:** по умолчанию открываются и используются только `shared` факты. Передавай `personal=true` (`--personal`) ТОЛЬКО в явно запрошенном личном контексте этого человека и никогда не выноси личные сведения в общие сводки и отчёты.
- **Пакет к перф-ревью или 1:1 (`review_packet`):** вызови `people_read(action="review_packet", id=ID, start="YYYY-MM-DD", end="YYYY-MM-DD", personal=false)` — за один вызов собираются датированные и недатированные (`undatedFacts`) факты карточки с определением даты по цитате или `Sources/Arrivals/`, связанные проекты и задачи (с их КР), а также события влияния в `Directions/` и `Archive/DirectionHistory/` (по общему `sourceId` или явному упоминанию имени/алиаса). По умолчанию `personal=false` строго исключает личные заметки; передавай `personal=true` только по прямому запросу владельца.
- **Сверить цитату с оригиналом:** `people_manage(action="evidence", id=ID, fact_id=FACT_ID)` (добавь `personal=true` только при явном личном запросе; CLI: `evidence ID FACT_ID`). Приведи текущую формулировку и отдельно исходную цитату, если они различаются.
- **Уточнить формулировку:** `people_manage(action="correct", id=ID, fact_id=FACT_ID, revision=REV, text="новая формулировка")` (CLI: `person-correct ID FACT_ID --revision REV --text "..."`). При конфликте ревизий перечитай карточку (`show`) и сверь правку.
- **Объединить дубликаты карточки человека (MCP):** проверь предпросмотр `record_lifecycle(action="merge_people", keep_id=KEEP_ID, merge_id=MERGE_ID, keep_revision=KEEP_REV, merge_revision=MERGE_REV, dry_run=true)`, подтверди у владельца и примени с `dry_run=false`. Переносятся уникальные факты, история версий, алиасы, обновляются группы, `Settings/Owner.md` и квитанции `Sources/Processed`, а дубликат архивируется.
