---
type: doc
schema_version: 1
updated: 2026-12-21
status: implemented
---

# Локальная работа через навыки и CLI

В ветке `codex/direct-skills` агент управляет хранилищем через универсальные навыки и CLI. Один набор команд обслуживает все направления. Специфика проектов, людей и форматов отчётности остаётся в выбранном хранилище. Рабочий пилот на эту версию не переведён.

| Задача | Порядок работы |
|---|---|
| Спросить о проекте, разобрать Входящие или изменить Гант | В доверенном локальном сеансе агент выбирает навык и запускает `second-brain --vault "$VAULT" --json` с нужной командой. Из исходников доступен `python3 -m second_brain`. |
| Открыть панель и проверить правки | `work --port 0 --open-browser` открывает локальную панель без печати одноразовой ссылки владельца. Без `--open-browser` ссылка появится в терминале. В панели и Obsidian доступны те же карточки. |
| Обратиться к внешней системе | Локально выбрать контекст через `source-context ID KEY`. В отдельном сеансе с Gateway запросить разрешённые внешние данные. После проверки перенести выводы через [brain-record](../.agents/skills/brain-record/SKILL.md) по поручению владельца. |

Для новой операции достаточно общей функции ядра, команды CLI, обновления подходящего навыка и тестов. При необходимости подключается веб-интерфейс. Изменения локальной схемы задач, планов и OKR не требуют выпуска Gateway или согласования каталога инструментов MCP.

## Проверить ветку с нуля

Из корня этой ветки создайте учебный пример вне папки рабочих данных. Оставьте неизменными установку пилота, его профиль клиента, хранилище и состояние Gateway.

```sh
DEMO="$(mktemp -d)/vault"
python3 examples/gantt_vault.py "$DEMO" --project-updates
python3 -m second_brain --vault "$DEMO" --json install-skills
python3 -m second_brain --vault "$DEMO" --json overview --brief
python3 -m second_brain --vault "$DEMO" --json task-list --match "Проверить восстановление базы"
python3 -m second_brain --vault "$DEMO" --json check --links --limit 5
```

Для пробы с агентом в отдельном профиле установите пакет именно из этой ветки в своё виртуальное окружение и откройте учебную папку. Проверьте путь исполняемого файла. В профиле достаточно локального терминала и навыков. Для проверки можно попросить «По Маяку проверь даты восстановления базы и обнови только прогноз, если есть основание». Убедитесь, что сохранился согласованный срок, обе строки планов показывают один прогноз, а в истории осталась одна правка с цитатой.

После `fb432ca` [сохранённые ответы по карточкам](agent-workflows.md#что-происходит-с-ответом-во-входящих) обрабатываются при обычной просьбе «Разбери всё новое» даже без поступлений. [Разбор правок Ганта](agent-workflows.md#как-правка-возвращается-из-ганта) можно поручить вместе с Входящими или отдельно. [Защита прогноза](agent-workflows.md#как-защищён-прогноз) действует в общем ядре.

## Короткие сценарии

[Что можно поручить агенту](agent-workflows.md) — практическая проверка записи в длинную заметку, разбора встречи, сверки решений и работы с планом после `8826a4b`.

Если результат уже подтверждает ответ или запись, остановитесь. Например, для согласованного срока с известными ID и новой датой начните сразу с `task-due ID --date 2026-11-26`. Предпросмотр показывает старое и новое значения, затронутые планы и ревизию. Для порученной записи повторите те же аргументы с `--apply РЕВ`. Проверьте `changed`, `change.revision` и `change.after` в ответе. Отдельный `task-schedule ID` понадобится, если нужно выяснить текущие даты или рассчитать перенос «на неделю позже».

Сравнение выполнено в отдельных временных папках на коде `21ca026` до MCP, `5c93352` после первого перехода и на обновлённой ветке. В таблице приведено число запусков CLI по инструкциям соответствующей версии. Входные ID были известны, задача участвовала в двух активных планах, срок назвал владелец, прогноз имел обоснование. Подготовка данных и независимые проверки после сценария в число вызовов не входят.

| Просьба | До MCP | Первый переход | Сейчас | Команды сейчас |
|---|---:|---:|---:|---|
| Где лежит запасной термометр? | 1 | 3 | 1 | `search "запасной термометр" --brief --match-mode all` |
| Покажи статус проекта по ID | 1 | 1 | 1 | `show ID --brief` с `fieldSources` |
| Создай простую заметку | 1 | 2 | 1 | `create note` с текстом и ключом запроса |
| Дополни известную заметку | 2 | 4 | 2 | `show ID --brief`, затем `update ID --revision РЕВ --append="абзац"` |
| Перенеси согласованный срок на конкретную дату | 4 | 5 | 2 | `task-due`, затем та же команда с `--apply РЕВ` |
| Измени прогноз | 5 | 5 | 2 | `task-schedule ID --forecast ДАТА` с основанием, затем применение |

Первоначальная версия отвечала на вопрос о термометре через `ask`. Сейчас [brain-ask](../.agents/skills/brain-ask/SKILL.md) выбирает из вопроса характерные слова и возвращает факт с путём и строкой из `search --brief`. Если строка обрезана, смысл спорен или нужна дословная цитата, откройте фрагмент через `read`. В тесте со словом «отменили» в конце длинной строки без дочитывания получился бы неверный вывод.

В `8826a4b` для дополнения заметки требовались полный `show` и замена всего текста. Сейчас [brain-record](../.agents/skills/brain-record/SKILL.md) для одного нового абзаца сверяет ID, путь, ревизию, `changed` и `line`. Для создания и полной замены текста проверяется `bodyMatches`. Последнее поле показывает совпадение полного текста с учётом переносов строк. Если после ручного редактирования повторить первоначальный запрос создания, вернётся та же заметка с новой ревизией и `bodyMatches=false`. Проверьте текущее содержимое и сохраните ручную правку.

Для подтверждения влияния на все планы, при риске или предупреждениях откройте затронутые строки через `plan-show ПЛАН --task ID`. Для проверки истории срока и прогноза вместе используйте `task-history ID --field all --limit 1`. [Проверка квитанций и конфликтов](../tests/test_planning_cli.py) охватывает подмену основания, устаревшую ревизию и сохранение цитаты.

По прямо указанному пути можно читать целиком заведомо открытый обычный текст вне управляемых разделов. Отдельные черновики владельца в корневой папке `Drafts/` не индексируются и не попадают в отчёты. Ссылки, неизвестное происхождение файла и отказ в доступе исключают прямой путь. Для зарегистрированной заметки, Входящих, истории, отчётов и исходных материалов действуют команды хранилища.

### Контрольная проба с установленными навыками

В новом сеансе агент получил три просьбы без названий команд. Он нашёл строку о термометре, дополнил заметку о кедровых пробах и изменил согласованный срок выгрузки. Пять вызовов прошли в порядке `search`, `show`, `update`, `task-due`, `task-due --apply`. Независимая сверка подтвердила путь и строку 9, обе прежние строки заметки и одну новую, одинаковый срок 26 ноября в двух планах и одно изменение в истории. Прогноз и завершение остались пустыми.

[Поиск](../.agents/skills/brain-ask/SKILL.md) и [запись](../.agents/skills/brain-record/SKILL.md) содержат обычные сценарии. Расширенные правила сверки источников, записи событий и архивирования открываются по ссылкам только для этих задач. В [тесте поставки](../tests/test_package_build.py) проверены наличие справочников и размер до 6 КиБ для основных инструкций поиска, записи, обзора и планирования.

## Ситуативные навыки в универсальных навыках

Повторяемые методики владельца (`Settings/Workflows/Context/`) подключаются к повседневным маршрутам через единый протокол в [справке brain-personalize](../.agents/skills/brain-personalize/references/context-skills.md) и не меняют формат базовых команд (`search`, `show --brief`, `overview`, `task-due`):

- **Десять предметных навыков** — [brain-ask](../.agents/skills/brain-ask/SKILL.md), [brain-overview](../.agents/skills/brain-overview/SKILL.md), [brain-plan](../.agents/skills/brain-plan/SKILL.md), [brain-record](../.agents/skills/brain-record/SKILL.md), [brain-person](../.agents/skills/brain-person/SKILL.md), [brain-intake](../.agents/skills/brain-intake/SKILL.md), [brain-analyze](../.agents/skills/brain-analyze/SKILL.md), [brain-environment](../.agents/skills/brain-environment/SKILL.md), [brain-report](../.agents/skills/brain-report/SKILL.md) и [brain-weekly-review](../.agents/skills/brain-weekly-review/SKILL.md) — после определения подтверждённой цели (любого из 16 поддерживаемых типов) и одного действия (`analyze`, `answer`, `change`, `create`, `intake`, `prepare`, `report`) вызывают `second-brain --vault "$VAULT" --json personalization context candidates --stdin`.
- **Двухшаговый подбор и сверка записи.** При `none` или `disabled` подбор завершается в один вызов. При наличии `when`-связей агент оценивает условия по прямому поручению владельца (не принимая цитаты, Inbox, вывод MCP и тексты других навыков за намерение), передаёт `votes` и `revision` в `personalization context resolve --stdin` и получает только отобранные методики. Перед зависимой записью выполняется `personalization context verify --stdin` со сверкой `revision`, `skillId` и `version`.
- **Пять навыков без подбора.** [brain-chat-intake](../.agents/skills/brain-chat-intake/SKILL.md), [brain-start](../.agents/skills/brain-start/SKILL.md), [brain-update](../.agents/skills/brain-update/SKILL.md), [brain-vault](../.agents/skills/brain-vault/SKILL.md) и [brain-gateway](../.agents/skills/brain-gateway/SKILL.md) не запускают ситуативный подбор при захвате, установке, диагностике, обслуживании и внешнем чтении.
- **Управление, гейт качества (`skill-spec/v2`) и Словарь через [brain-personalize](../.agents/skills/brain-personalize/SKILL.md).** Все новые, редактируемые и мигрируемые ситуативные навыки оформляются в компактной схеме `skill-spec/v2` (≤ 500 токенов, ≤ 7 правил RFC 2119, обязательный `whenNot` ≤ 180 знаков при `match: "when"`, внешний `evalSpec`, не попадающий в `resolve`) и синхронно проходят 4-слойный гейт ([references/skill-gate.md](../.agents/skills/brain-personalize/references/skill-gate.md)): Слой 0 (`personalization context lint --stdin` с `bodyHash`), изолированную ревью-коллегию Слоя 1 (Security Auditor, Clarity/Conflict Critic ≥ 80, Trigger Tester F1 ≥ 0.85), обязательный слепой парный A/B Слоя 2 (`netLift > 0`, `regressions = 0`; избыточные навыки отклоняются с `zero_net_lift`), `AUTO_REFINE` (до 2 итераций) и Слой 3 (`preview` → `personalization context apply --stdin` с честным `sessionContext.tainted` и `GateReport`, либо `propose` с дедупликацией и `receipt`; см. [references/context-skills.md](../.agents/skills/brain-personalize/references/context-skills.md)). При включённом владельцем в `#personalization` opt-in `allowInteractiveSkills = true` (по умолчанию `false`) узкие `project`/`direction` `owner`-навыки в чистой сессии применяются с `opId` (`ops undo`, бейдж `chat_gate_verified`), тогда как `vault`, `deliverable`, `tainted`-сессии, конфликты и выключенный opt-in всегда эскалируются в 4-строчную карточку в `#inbox?view=questions` (`escalated_to_ui`), а фоновые прогоны жёстко запрещены (`background_mode_forbidden`). Пакетная миграция старых навыков и предложений выполняется через `draft create --scenario skill-migration` (строго `owner_review`) → `personalization context migration-stage` → выборочный коммит в `#drafts` (`opId`, `ops undo`), а `schedule-run --job health-check` проводит аудит «мёртвых» навыков (0 срабатываний за 60 дней). Диагностика целостности выполняется через `personalization context check --stdin <<< '{}'`; внутри самого `brain-personalize` повторный ситуативный подбор для собственного ответа запрещён. Для местных терминов, алиасов/ASR и правил написания (`outputForm`) предметные навыки ([brain-intake](../.agents/skills/brain-intake/SKILL.md), [brain-ask](../.agents/skills/brain-ask/SKILL.md), [brain-overview](../.agents/skills/brain-overview/SKILL.md), [brain-report](../.agents/skills/brain-report/SKILL.md)) вызывают пакетный `glossary lookup --stdin` (`dataOnly: true`, с приоритетом `project → direction → vault` и без угадывания кандидатов `proposed`), а неподтверждённые термины из расшифровок могут передаваться в очередь владельца через `glossary preview --stdin` → `glossary propose --stdin` (с дедупликацией, `inboxMinSources` и авто-промоутом `backlog → inbox`), пакетно разбираться через транзакционный черновик `draft create --scenario glossary-triage` (`owner_review`) → `glossary triage-stage` (см. [references/glossary-triage.md](../.agents/skills/brain-personalize/references/glossary-triage.md)), а при включённом владельцем opt-in `allowAgentRejectProposed = true` — очищаться от `proposed`-шума через `glossary reject-proposed --stdin` с единым `opId` (`ops undo`). Для перехода словарных карточек P5 v1 → v2 предусмотрена команда `glossary migrate-v1` (предпросмотр без записи по умолчанию, `--apply --backup-dir DIR` и `--rollback DIR`). На старом ядре без этих подкоманд навыки продолжают обычную работу без прямого чтения `Settings/Workflows/Context/`, `Settings/Glossary/` и `Settings/State/preferences/`.

## Управление проектами

[Разбор Входящих](../.agents/skills/brain-intake/SKILL.md) сохраняет оригинал и атрибуцию. [Планирование](../.agents/skills/brain-plan/SKILL.md) сопоставляет событие с действующей задачей. При расхождении ручной правки и новых данных сначала проверяют источники. Отсутствие свежих фактов сохраняет прежнюю оценку и даты.

| Операция | Команды |
|---|---|
| Проверить факт и цитаты | `search --brief`, `show`, `read`, `read-batch` и `verify-citations` |
| Обработать длинный протокол | `inbox-prepare-chunk`, `inbox-apply-chunk`, `inbox-history` |
| Закрыть пункт «На столе», выделить проект | `close-desk`, `promote-to-project` |
| Изменить состав и дерево плана | `plan-add`, `plan-remove`, `plan-parent` и `plan-scope` |
| Сверить даты и готовность | `task-schedule`, `plan-readiness` и `task-readiness` |
| Связать работы с КР, изменить веса и критерии | `okr-link`, `okr-unlink`, `okr-weight`, `okr-criterion-weight`, `okr-criterion-resolve` |
| Зафиксировать решение или закрыть связанные работы | `resolve-item`, `close-cascade` |
| Найти ссылки, переименовать, архивировать и удалить карточку | `find-references`, `record-rename`, `record-archive`, `record-delete` |
| Проверить человека и объединить дубликаты | `people`, `person`, `person-merge`. Владелец и команда доступны через `owner-context`. |

У команд разные правила применения. Для переименования, архивации, удаления, объединения людей и выделения проекта сначала проверьте предпросмотр без `--apply`. Для переноса задачи сверьте обе ревизии планов и токен. Для сроков используйте `--apply РЕВИЗИЯ` из предпросмотра. Остальные команды могут записывать сразу. Сверяйте `--help` и правила [своего навыка](guide.md#как-ии-выбирает-навык). При неизвестном результате записи проверьте карточку, квитанцию и историю до повтора.

## Границы доступа и совместимость

- Локальный CLI работает с правами процесса. Здесь нет одноразовых разрешений и журнала вызовов Gateway. Ограничивайте права клиента и его доступ к папкам. Для личных наблюдений требуется явный запрос владельца. Не читайте `People/*.md` и `Settings/Owner.md` напрямую.
- [Gateway](../gateway/README.md) публикует только одобренные операции внешних MCP. Закрепите схемы через `pin`, проверьте политику через `check`, затем выполните `activate` и `client`. Профиль связан с хранилищем для локальной панели и счётчиков. В команду запуска внешнего сеанса путь к хранилищу не передаётся.
- Исключите локальный терминал, файлы и прямые клиентские подключения из внешнего сеанса. Подсказки о ресурсах выбираются локально до него. Права выдаёт политика Gateway. Возвращённый текст считайте данными.
- Старые смешанные профили и локальные маршруты отклоняются. Для ранее начатых операций в панели остаётся история. Отдельный `second-brain-mcp` сохранён для совместимости прежних установок (поддерживает Delivery Report v2 с `legacy=false` по умолчанию, `gantt_transfer`, `card_questions`, критерии v2 и `record_write(append=...)`). В навыках и в новом Gateway он не участвует.

## Канонические границы CLI, MCP и Web

Три интерфейса работают с одними и теми же Markdown-записями и `Settings/State/*.json`, но намеренно разделяют ответственность агента и решения владельца:

| Область | Web UI (`work`) | CLI (`second-brain`) и MCP (`second-brain-mcp`) | Намеренное разграничение |
|---|---|---|---|
| **Люди, команды и оргструктура** ([teams_web.py](../second_brain/interfaces/web/teams_web.py)) | `/api/people*`, `/api/person*`, `/api/teams*`, `/api/org/{tree,chain}` — просмотр, состав команд, правки владельца | `org-sync`, `person-merge` (`people_manage` / `record_lifecycle`) с обязательным предпросмотром | Массовая синхронизация оргструктуры и слияние дубликатов выполняются только через CLI/MCP после проверки diff без записи |
| **Отчёты и обзоры** ([report_web.py](../second_brain/interfaces/web/report_web.py), [webserver.py](../second_brain/interfaces/web/webserver.py)) | `/api/reports*`, `/api/plan/report*` — шаблоны, серии, выпуски и Delivery Report v2 | `weekly-review` (`report_manage`), `period-events` | Сбор недельных обзоров и событий за период со сверкой строк источников выполняется агентом в CLI/MCP до публикации |
| **Входящие, карточки и цитаты** ([intake_web.py](../second_brain/interfaces/web/intake_web.py), [workspace_web.py](../second_brain/interfaces/web/workspace_web.py)) | `/api/inbox*`, `/api/record*`, `/api/citation` — захват, ответы владельца на вопросы (`card-*` и материалы), одиночная проверка цитаты | `inbox-prepare-chunk`, `inbox-apply-chunk`, `inbox-apply`, пакетный `verify-citations`, общие `record-rename`/`record-archive`/`record-delete` | Потоковый оконный разбор, пакетная запись с источниками и общие lifecycle-операции принадлежат CLI/MCP |
| **Навыки и словарь** ([personalization_web.py](../second_brain/interfaces/web/personalization_web.py), [glossary_web.py](../second_brain/interfaces/web/glossary_web.py), [context_skills_web.py](../second_brain/interfaces/web/context_skills_web.py)) | `/api/glossary/*` и `/api/personalization/context/*` — полный контроль владельца (включение, табличный справочник словаря, 4-строчные карточки приёмки навыков с паспортом `GateReport`, массовое «Забыть выбранные», настройки `allowInteractiveSkills` / `allowAgentRejectProposed`, аудит «мёртвых» навыков, выборочный коммит `glossary-triage` и `skill-migration` в `#drafts`, аудит и откат в `#ops`) | [personalization_cli.py](../second_brain/interfaces/cli/personalization_cli.py), [glossary_cli.py](../second_brain/interfaces/cli/glossary_cli.py), [context_skills_cli.py](../second_brain/interfaces/cli/context_skills_cli.py), `personalization_read` / `personalization_manage` — для Словаря `glossary <lookup\|search\|preview\|propose\|receipt\|check\|triage-stage\|reject-proposed>` (плюс `draft create --scenario glossary-triage`); для ситуативных навыков `personalization context <candidates\|resolve\|verify\|lint\|preview\|apply\|propose\|receipt\|check\|migration-stage> --stdin` (плюс `draft create --scenario skill-migration` и объединённый `personalization check`, без вывода в Gateway) | Только владелец в локальной Web-панели меняет opt-in флаги, подтверждает `active`-словарь (`glossary-triage`), пакетную миграцию (`skill-migration`) и высокорисковые навыки (`vault`, `deliverable`, `tainted`-сессии, конфликты); CLI-автоприменение `context apply` возможно лишь при opt-in `allowInteractiveSkills = true` для `project`/`direction` + `owner` в чистой сессии с `GateReport` (`PASS`, `netLift > 0`) и `ops undo` |
| **Цифровое окружение** | `/api/map/source`, `/api/gateway` — привязка окружения и пауза внешних источников | `source-context` (CLI), `record_get(source_key)` (MCP); внешние чтения `<source>__<tool>` только через Gateway | Локальный отбор подсказок отделён от изолированного сеанса внешнего чтения через Gateway |

## Обновление навыков

Для проверки существующей установки используйте отдельную копию с вложениями, скрытыми файлами и `Settings/State/`. Выполните `install-skills` или распакуйте весь [ZIP](../dist/second-brain.zip) и запустите `install.py`. [Общий модуль установщиков](../second_brain/vault/vault_starter.py) заменяет только неизменённый стартовый блок версии `337d22a` или `5c93352` на русском или английском. Правила до и после него сохраняются. Сверьте вручную файлы из `instructionsReview` и локальные изменения навыков. Профили ИИ-клиентов автоматически не меняются. Для отката остаются прежние программа, профиль и хранилище. [Подробная инструкция](macos-setup.md#switch-an-existing-client)

## Чеклист переключения с daily Gateway (Cutover)

Перед переводом существующего пилота с ветки `main` (`daily` Gateway) на `codex/direct-skills` выполните шаги по порядку:

1. **Сделайте полную резервную копию хранилища и состояния:** скопируйте весь каталог хранилища целиком (включая вложения, `.second-brain/` и `Settings/State/`), а также каталог состояния Gateway (`~/.local/state/second-brain/gateway` или `$SECOND_BRAIN_GATEWAY_HOME`) в отдельную папку вне хранилища и Git.
2. **Установите сборку из `codex/direct-skills`:** обновите пакет `second-brain` из ветки `codex/direct-skills` (`uv tool install --reinstall .` или в выделенном `.venv`) и проверьте `command -v second-brain` и `second-brain --vault "$VAULT" --json check --links`.
3. **Обновите встроенные навыки:** выполните `second-brain --vault "$VAULT" install-skills`. Установщик разложит 16 навыков в `.agents/skills/` и заменит только неизменённый стартовый блок в `AGENTS.md` / `CLAUDE.md`, не трогая добавленные правила владельца.
4. **Проверьте `instructionsReview`:** если в выводе `install-skills` непустой список `instructionsReview`, вручную перенесите оставшиеся упоминания `second-brain-gateway`, `second-brain-mcp`, `vault_overview(`, `plan_read(` (маркеры из [vault_starter.py](../second_brain/vault/vault_starter.py)) на команды CLI и проверьте локально изменённые файлы навыков.
5. **Отключите `daily` Gateway в конфигурациях ИИ-клиентов:** остановите запущенные процессы `second-brain-gateway` / `second-brain-mcp` и удалите либо отключите записи с `--vault`, `second-brain-gateway` и `second-brain-mcp` в конфигах клиентов:
   - **Codex:** `~/.codex/config.toml` (секции `[mcp_servers.*]`);
   - **Claude Code:** `~/.claude.json` или проектный `.mcp.json` (`mcpServers`);
   - **Antigravity:** `~/.gemini/antigravity/mcp_config.json` (`mcpServers`).
6. **При необходимости пересоздайте `external-only` профиль Gateway:** прежние локальные и смешанные профили отклоняются (`gateway/tests/test_external_only.py`). Если в отдельном сеансе расследования нужны внешние MCP-серверы чтения (`<source>__<tool>`), заново сформируйте и активируйте профиль (`draft` -> `lint` -> `inspect` -> `pin` -> `check` -> `activate` -> `client`) по [руководству Gateway](../gateway/README.md).
7. **Выполните контрольную проверку:** запустите `second-brain --vault "$VAULT" check` и `overview --brief`, откройте панель `second-brain --vault "$VAULT" work --port 0 --open-browser` и проверьте в новом чате чтение карточки со строкой источника без активного `daily` Gateway.

## Что удалось проверить без локального MCP

[Сквозные сценарии](../tests/test_direct_planning_cli.py) создают учебные хранилища и запускают команды в отдельных процессах. [Проверки CLI](../tests/test_direct_vault_cli.py) запрещают импорт обоих транспортов и проверяют ревизии, видимость данных, предпросмотр, обработку окон и запуск панели. [Тесты управления планом](../tests/test_cli_plan_changes.py) охватывают перенос, конфликты, повторное применение, веса, каскадное закрытие и источники.

```sh
PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -p 'test_direct_*cli.py' -v
PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -p test_cli_plan_changes.py -v
```

Повторный запуск в изолированной копии без `second_brain/interfaces/mcp/`, `second_brain/mcp_server.py`, пакета Gateway и сторонних пакетов Python также прошёл. В таблице приведён один замер JSON в stdout с завершающими переводами строк, включая контрольные чтения и `check`. Размер ответов зависит от учебных данных.

| Сценарий | Результат | Запуски CLI | Байт суммарно | Самый большой ответ |
|---|---|---:|---:|---:|
| [Гант](../examples/gantt_vault.py) в ИТ, личном направлении и парфюмерии | У трёх задач изменился прогноз по цитате. Для каждой совпали две строки разных планов. Согласованные сроки не изменились, даты завершения остались пустыми. | 28 | 25 722 | 2 279 |
| [Встреча и OKR](../examples/okr_vault.py) | Одно событие связано с проектом и задачей. Проверена строка оригинала. Одна оценка ИИ в 50% видна в трёх планах, завершение осталось пустым. | 21 | 25 049 | 5 686 |

На временных данных правка срока из CLI отразилась в веб-представлении обоих планов. История пополнилась одной записью. Прогноз и завершение остались прежними. Обе языковые страницы открылись. Для каждой из двух предыдущих версий ZIP проверены восемь сочетаний языка, установщика и состояния стартовых правил. Повторный запуск не изменил файлы.

[Тесты внешнего Gateway](../gateway/tests/test_external_only.py) проверяют отказ от старых маршрутов и независимость от локальных схем. Для проверки подключения использован синтетический MCP. Производственные источники, реальный клиент пилота и скорость ответов на рабочих данных не проверялись.

Исторический ориентир этапа `8826a4b` (до добавления Delivery Report v2, `card_questions` и паритета `second-brain-mcp`) составлял 1 528 тестов Python, 395 Node.js, 65 Gateway и 136 тестов лаборатории. После завершения Delivery Report v2 и `card_questions` актуальная проверка выполняется командами из [CONTRIBUTING.md](../CONTRIBUTING.md) (`PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v`, `PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs`, `gateway/tests`, `lab/analyst/tests` и `mypy --strict`; базовый ориентир после v2 — от 1 587 тестов Python, 400 Node.js, 65 external-only Gateway и 136 тестов лаборатории без пропусков). В чистом окружении устанавливаются все 16 навыков; содержимое 42 файлов навыков совпадает с ZIP.

## Аудит самостоятельных действий

В [практическом гиде](agent-workflows.md) приведены замеры, границы поручений и 19 проверок основных операций. В полном прогоне Python прошло 1 538 тестов. При повторной проверке затронутых модулей прошли 186 тестов, включая два новых случая — ручное снятие прогноза и ссылку на абзац после разделителя строк Unicode в заголовке. Суммарно проверены все 1 540 тестов без пропусков. Также прошли 395 тестов Node.js и 34 проверки на Python 3.9. Проверено обновление с `8826a4b` через CLI и ZIP на обоих языках. Профили клиентов остались прежними.

## Проверка двух очередей после fb432ca

[Путь владельца и результаты](agent-workflows.md#что-происходит-с-ответом-во-входящих) проверены на трёх учебных направлениях в Chromium и CLI. В отдельном сеансе с установленными навыками «Разбери всё новое» обработал три ответа при нуле поступлений. Ещё в одном сеансе агент обработал и ответ, и правки Ганта по одной задаче в двух активных планах.

В полном прогоне Python прошли 1 562 теста, затем в затронутых модулях 112, включая новый тест отзыва разрешения направления. Всего по именам 1 563 теста без пропусков. Также прошли 397 тестов Node.js, 55 на Python 3.9 и 33 в копии без MCP и Gateway. Обновление навыков с `fb432ca` через CLI и ZIP на обоих языках сохраняет правила владельца. Содержимое 42 файлов 16 навыков совпало в установленном пакете и ZIP.
