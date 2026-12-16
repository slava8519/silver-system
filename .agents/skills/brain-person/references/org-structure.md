# Оргструктура компании, справочник и массовый синк (`org_sync`)

В разрешённом профиле MCP используй `people_read` для чтения и `people_manage` для изменений; только для явно автономной установки используй CLI (`second-brain --vault "$VAULT" ...` или `python3 -m second_brain --vault "$VAULT" ...`).

- **Жёсткий барьер приватности `People/`:** никогда не читай файлы `People/*.md`, `People/Directory/*.md`, `People/Groups/*.md` или `Settings/Owner.md` напрямую через `read_file`, `cat`, `grep`, `rg`. Карточки и контекст владельца получай через `people_read`, изменения вноси через `people_manage`. Кандидатов ищи через `people_read(action="list", match=ИМЯ)`. Персональные наблюдения оставляй закрытыми (`personal=false`), если владелец не запросил их явно.

## Контекст с нулевого хода и навигация по компании

1. **«Я» и «моя команда» (Turn-0 якорь):** при заданном контексте владельца в `instructions` и `vault_overview(mode="attention").ownerAnchor` может присутствовать краткая сводка (`Active Vault Owner Context` с общими данными и максимум 15 активными участниками). Доступен и ресурс `vault://owner`. Для решений о владельце или составе команды сверь явные связи и строки через `people_read(action="owner_context")` с пагинацией.
2. **Коллеги, отделы, зоны ответственности и эскалация по компании:**
   - **Дерево подразделений:** `people_read(action="org_tree", depth=3, include_members=false)` (CLI: `org-tree --depth 3`). Передай `root_id=UNIT_ID` для отдельной ветки, `include_inactive=true` для архивных узлов.
   - **Цепочка подчинения и эскалации:** `people_read(action="org_chain", id=PERSON_OR_TEAM_ID, include_peers=false)` (CLI: `org-chain ID`). Возвращает орг-путь вверх до корня, эффективного руководителя (явный `## Руководитель` приоритетнее `lead` группы/родителя), прямых подчинённых и подгруппы вниз.
   - **Поиск по справочнику:** `people_read(action="list", match="...", team_id=..., subtree=true, placement="root"|"directory"|"all", status="active"|"inactive"|"all", leads_only=true)` (CLI: `people --match ... --team-id ... --subtree --placement ... --status ... --leads-only`). `match` ищет по ФИО, алиасам, должности (`role`), фокусу (`focus`), контактам (`contacts`) и названию подразделения.
   - Для уточнения группы используй `people_read(action="teams")`, затем `team_show` по ID. Проверяй принадлежность по явной связи.

## Двухуровневая раскладка карточек людей

- **Корень `People/<Имя>.md` (`placement="root"`):** владелец, его прямая команда и ближний круг (карточки с 1:1, `PerfRew`, личными наблюдениями).
- **Справочник `People/Directory/<Имя>.md` (`placement="directory"`):** внешние коллеги и сотрудники компании (компактные карточки без пустых секций `PerfRew` и `## Личные наблюдения`).
- При переходе человека в другой отдел его файл **не перемещается** — меняется только ссылка членства в `People/Groups/*.md`. Существующие карточки в корне `People/` никогда не переносятся автоматически в `People/Directory/`.

## Сценарий: владелец передал оргструктуру в произвольном виде

1. **Прочитать исходник:** если файл в Excel/Word/PowerPoint/PDF/Keynote — сначала извлеки текст через `extract-text` (или `read_lines` для текста/Markdown). Для больших компаний (300–1 000+ человек) разбирай по подразделениям (`mode="upsert"`) либо запиши нормализованный JSON во временный файл и передай `payload_path`.
2. **Подготовить структуру для `org_sync`:**
   - `units`: массив объектов `{unit_path: "Компания / Дирекция / Отдел", group_kind?: "company"|"division"|"department"|"team"|"group", summary?, aliases?, external_id?, status?}` (либо `name` + `parent_path_or_id`). Цепочка узлов в `unit_path` создаётся автоматически.
   - `people`: массив объектов `{name, aliases?, role?, focus?, contacts?, units?: [...], lead_of?: [...], manager?: "...", external_id?, status?: "active"|"inactive", placement?: "directory"|"root"}`. Матричное подчинение отражай списком в `units` и, если прямой руководитель отличается от `lead` отдела, явным полем `manager`.
   - Выбери `mode`: `"upsert"` (дозагрузка/обновление ветки, остальные подразделения не трогаются) или `"full"` (полная сверка всей компании: пропавшие сотрудники переводятся в `status: inactive`, файлы не удаляются).
   - Оставь `default_placement="directory"`, чтобы новые коллеги попадали в `People/Directory/`, а существующие карточки ближнего круга остались в корне `People/`.
3. **Фаза 1 — предпросмотр (`dry_run=true`):**
   - Вызови `people_manage(action="org_sync", units=[...], people=[...], mode="upsert", default_placement="directory", dry_run=true)` (или с `payload_path`; CLI: `org-sync --payload-path file.json`).
   - Для `payload_path` используй абсолютный путь к JSON вне хранилища. Через Gateway владелец подтверждает чтение файла даже при предпросмотре. Прямой MCP читает его только из папки `SECOND_BRAIN_IMPORT_DIR`, выбранной владельцем при запуске. Подтверждение чтения не заменяет сверку плана.
   - Покажи владельцу сводку (`createUnits`, `updateUnits`, `createPeople`, `updatePeople`, `moveMemberships`, `markInactive`), а также все `ambiguous` (тёзки без `external_id`) и `cycles` (если обнаружены). Автослияние тёзок запрещено — при наличии `ambiguous` уточни выбор у владельца и добавь `id` или `external_id`.
4. **Фаза 2 — подтверждённое применение (`dry_run=false`):**
   - После подтверждения владельца вызови `people_manage(action="org_sync", ..., dry_run=false, plan_hash=PLAN_HASH)` (CLI: `org-sync --payload-path file.json --apply PLAN_HASH`).
   - Изменения применяются атомарно; `## Общие факты`, `## Личные наблюдения`, ручные заметки и `PerfRew` в существующих карточках не затрагиваются.
5. **Привязка контекста владельца (при необходимости):** проверь `people_read(action="owner_context")` и, если нужно, обнови `owner` / `team` в `Settings/Owner.md` через `people_manage(action="owner_context", revision=REV, owner=..., team=...)`.

## Точечное редактирование

- **Обновить подразделение:** `people_manage(action="team_update", id=TEAM_ID, revision=REV, parent=PARENT_ID|null, leads=[ID,...], group_kind=..., summary=..., status="active"|"archived", aliases=[...], external_id=...)` (CLI: `team-update`).
- **Обновить профиль человека:** `people_manage(action="person_update", id=PERSON_ID, revision=REV, role=..., focus=..., contacts=..., manager=MGR_ID|null, status="active"|"inactive", aliases=[...], external_id=...)` (CLI: `person-update`).
