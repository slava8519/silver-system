# Группы людей и команда владельца

Если подключён MCP-сервер `second-brain`, вызывай `people_manage` напрямую; иначе используй CLI (`second-brain --vault "$VAULT" ...` / `python3 -m second_brain --vault .. ...` из `.runtime`). Выбранное хранилище хранит карточки людей, их групп и настройки владельца.

## Контекст владельца и подбор исполнителя

- **«Я», «моя карточка», «моя команда»:** вызови `people_manage(action="owner_context", limit=5)` (CLI: `owner-context --limit 5`). Поля `owner` и `team` показывают выбранные карточки (`null`, если не заданы). Укажи основание выбора ссылкой на `path` со строкой `ownerLine` или `teamLine`. У участников `members[].line` указывает строку в `team.path`, а `members[].path` ведёт к карточке человека. При `missing` сообщи, что карточка по ID недоступна; при `truncated` дочитай через `offset`.
- **«Кому из моей команды поручить?»:** проверь общие факты участников через `people_manage(action="show", id=MEMBER_ID)` (добавь `direction=ID`, если направление известно). Ссылку на роль подтверди через `people_manage(action="evidence", id=MEMBER_ID, fact_id=FACT_ID)` (`path` и `start` из оригинала). При отсутствии подтверждения на первой странице дочитай следующие страницы состава и фактов и честно сообщи результат. Адресных вызовов (`owner_context`, `show`, `evidence`) достаточно — полный протокол открывай по отдельной просьбе (`inbox_manage(action="original", ...)`). Доступность и финальное назначение требуют собственных оснований. Если выбор `owner` или `team` нужен и не задан, уточни его у владельца.

## Управление людьми, группами и выбором владельца

- **Создать человека:** сначала проверь дубликаты через `people_manage(action="list", match="имя", limit=5)` (используй один ID во всех группах). Для новой карточки: `people_manage(action="create", kind="person", name="имя", request_id=КЛЮЧ)` (CLI: `person-create`). Тёзок различай по ID и подтверждённым сведениям.
- **Группы:** поиск групп — `people_manage(action="teams", match="название", limit=5)` или по участнику `person=ID` (фильтры можно объединять; CLI: `team-list`). Создание — `people_manage(action="create", kind="team", name="название", request_id=КЛЮЧ)` (`team-create`, при повторе сохраняй прежний `request_id`).
- **Состав и переименование группы:** прочитай `people_manage(action="team_show", id=TEAM_ID, limit=5)` (`team-show`).
  - Добавить/исключить участника: `people_manage(action="team_member", id=TEAM_ID, person=PERSON_ID, present=true|false, revision=REV)` (`team-member`).
  - Переименовать: `people_manage(action="team_rename", id=TEAM_ID, name="новое название", revision=REV)` (`team-rename`). Сверь результат через `team_show`, а если это выбранная команда — также в `owner_context` по `teamLine` (при устаревшем тексте ссылки из прежней версии повтори переименование в текущее имя).
- **Выбрать или снять себя и свою команду:** сначала прочитай `owner_context` ради `revision`, затем передай только изменяемые поля в `people_manage(action="owner_context", revision=REV, owner=ID|null, team=ID|null)` (CLI: `--owner`, `--team`, `--clear-owner`, `--clear-team`). Выбор команды и добавление человека в её состав — отдельные действия; на конфликте перечитай актуальную версию.
