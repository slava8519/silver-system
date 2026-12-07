---
type: doc
schema_version: 1
updated: 2026-12-07
status: completed
---

# План упрощения и консолидации фронтенда и UI `second-brain`

Этот документ фиксирует **выполненный план (Волны 0–4 завершены)** по упрощению фронтенда ([second_brain/web/](../second_brain/web/workspace.html)), консолидации пользовательского интерфейса и синхронизации веб-слоя ([second_brain/interfaces/web/](../second_brain/interfaces/web/webserver.py)) после завершения серверных Волн 0–4 из [плана упрощения кодовой базы](codebase-simplification-plan.md). Все шаги сохраняют нулевые runtime-зависимости (`dependencies = []` в [pyproject.toml](../pyproject.toml)), отсутствие шага сборки/бандлера и полную проверяемость через `node --test tests/*.mjs`.

Связанные документы: [план упрощения кодовой базы](codebase-simplification-plan.md) · [правила проекта](../AGENTS.md) · [дорожная карта](../ROADMAP.md) · [статус сессий](../NEXT-SESSION.md) · [архитектурные тесты Python](../tests/test_architecture.py) · [тесты языка оболочки](../tests/workspace-language.test.mjs) · [упаковка колеса](../tests/test_packaging.py).

---

## 1. Текущий диагноз фронтенда и UI (baseline)

По результатам статического аудита `second_brain/web/`, серверных веб-адаптеров `second_brain/interfaces/web/` и тестовых наборов `tests/*.mjs`, `tests/browser/*.mjs` и `tests/test_*.py` на `07.12.2026`:

| Метрика | Текущее значение | Проблема |
|---|---|---|
| Веб-файлы в `second_brain/web/` | **72** файла (**17 282** строки): `54` JS (`13 588`), `14` CSS (`3 101`), `4` HTML (`593`) | Плоская папка из 54 JS-модулей без доменных границ и без разделения общего ядра и экранов (`+1` файл к прошлой оценке после добавления [org-tree.js](../second_brain/web/org-tree.js)). |
| Монолитные JS-модули `> 650` строк | **4** файла (`4 512` строк / `33,2%` всего JS): [workspace-messages-en.js](../second_brain/web/workspace-messages-en.js) (`1 566`), [gantt.js](../second_brain/web/gantt.js) (`1 481`), [offplan-gantt.js](../second_brain/web/offplan-gantt.js) (`788`), [workspace.js](../second_brain/web/workspace.js) (`677`) | Превышают потолок `650` строк из [AGENTS.md](../AGENTS.md); [workspace.js](../second_brain/web/workspace.js) прячет базовые DOM/API-хелперы в `653`-строчной IIFE с `0` экспортов. |
| Крупные JS-модули `300–650` строк | **9** файлов (`3 794` строки): [gantt-detail.js](../second_brain/web/gantt-detail.js) (`530`), [reports.js](../second_brain/web/reports.js) (`522`), [intake.js](../second_brain/web/intake.js) (`500`), [relation-map.js](../second_brain/web/relation-map.js) (`447`), [report-forms.js](../second_brain/web/report-forms.js) (`407`), [teams.js](../second_brain/web/teams.js) (`381`), [report-document.js](../second_brain/web/report-document.js) (`377`), [command-palette.js](../second_brain/web/command-palette.js) (`315`), [project-updates.js](../second_brain/web/project-updates.js) (`315`) | В одном файле смешаны роутинг, состояние экрана, формы, пагинация и рендеринг DOM. |
| Функции-комбайны `> 150` строк | **17** функций (+2 ровно по `150` строк): `planningView` (`1 358`), `drawChart` (`640`), `intakeViews` (`486`), `rowInspector` (`481`), `reportsView` (`470`), `offplanGanttView` (`402`), `mountRelationMap` (`379`), `teamViews` (`374`), `renderTimeline` (`250`), `activityCatalog` (`237`), `intakeForm` (`234`), `batchViews` (`219`), `boardPage` (`217`), `mountCommandPalette` (`216`), `draw` (`199`), `readIssue` (`162`), `issueForm` (`151`) | Вложенные замыкания на сотни строк блокируют модульное тестирование отдельных операций и повышают риск побочных эффектов при правках. |
| Граф JS-импортов и глобалы | `0` циклов (**0 SCC**), `0` записей `window.*`, пик fan-out: [workspace.js](../second_brain/web/workspace.js) (**23**), [gantt.js](../second_brain/web/gantt.js) (**16**), [gantt-detail.js](../second_brain/web/gantt-detail.js) (**10**) | Циклов и глобальных утечек нет, но корневой роутер и Гант перегружены прямыми зависимостями; лишь `2` файла ([activity-help.js](../second_brain/web/activity-help.js), [relation-map-help.js](../second_brain/web/relation-map-help.js)) используют `innerHTML`. |
| Дублирование JS-логики и мёртвые ключи i18n | Буфер обмена (`3×`), `obsidian://open` (`4×`), `Intl.DateTimeFormat` (`5×`), `crypto.randomUUID()` (`7` файлов: `6` напрямую + `1` с фолбэком в `offplan-gantt.js`), `409`-обработка (`12×`), `localStorage`/`sessionStorage` (`6×`), рендер таймлайна (`2×`), `9` мёртвых ключей в [workspace-messages-en.js](../second_brain/web/workspace-messages-en.js) | `ui`-мешок из [workspace.js](../second_brain/web/workspace.js) приходится пробрасывать параметром; хелперы без экспорта переписываются в каждом модуле; из `1 562` ключей `enMessages` `9` нигде не вызываются. |
| CSS-файлы, патчи и баг `auto`-темы | **14** CSS-файлов (`3 101` строка): [gantt.css](../second_brain/web/gantt.css) (`837`), [ui-polish.css](../second_brain/web/ui-polish.css) (`580`), [workspace.css](../second_brain/web/workspace.css) (`356`), [app.css](../second_brain/web/app.css) (`235`) и др. | **67,1%** (`389` строк) [ui-polish.css](../second_brain/web/ui-polish.css) — глобальные патчи поверх `10` CSS-файлов рабочей области (из `13` остальных CSS-файлов при `14` CSS-файлах всего; `35` общих нормализованных селекторов / `43` общих класса с `workspace.css`). Блок `@media (prefers-color-scheme: dark)` (`62` строки блока правил, `501–562`; `63` с комментарием строки `500`) — неполная копия `:root[data-theme="dark"]` (`222` строки, `278–499`; **`57` селекторов против `201`**, отсутствуют **`144` селектора**), что ломает тёмную тему в режиме `auto`. |
| Токены, `!important`, мёртвые селекторы и брейкпоинты | `41` токен в [app.css](../second_brain/web/app.css) (`38` цветовых/поверхностных/теневых + `3` шрифтовых `--sans`, `--serif`, `--mono`; `0` токенов отступов, радиусов, `z-index`; дубль `38` тёмных токенов `2×`); чисто-CSS скан находит `7` неопределённых (`4` битых в `workspace.css`: `--accent`, `--border`, `--surface-alt`, `--work-accent` + `3` из JS `style.setProperty`: `--depth`, `--gantt-title-col`, `--gantt-grid-lines`) и `3` нечитаемых в CSS (`--track-line`, `--work-cream` + `--gantt-grid-line` в `gantt.css:689` / `ui-polish.css:323, 529`), `635` raw hex, **`25` `!important`-объявлений (`22` строки)**, `7` мёртвых CSS-селекторов, `30` `@media`-ширин | Из `25` `!important` (`22` строки) **`19` объявлений (`17` строк)** находятся в `@media print` (`17/15` в `gantt.css:808-835`, `2/2` в `ui-polish.css:567, 579`) и лишь **`6` объявлений (`5` строк)** — вне печати (`2` в `gantt.css:420, 575`; вне `[hidden]`/`prefers-reduced-motion` во всём CSS только `1` — `.gantt-list-grid` в `gantt.css:420`). Отсутствие единой шкалы токенов и конфликт каскада приводят к тёмно-светлой рассинхронизации (включая `#offplan-gantt`, `/about.html`, `/guide`, `/source/*`), дублированию медиа-запросов (`5×` `600px` в `gantt.css`, `3×` `650px` в `workspace.css`) и росту специфичности. |
| HTML-оболочки и фрагментация UI | **4** статических HTML (`593` строки: `workspace.html` `50`, `en/workspace.html` `50`, `about.html` `248`, `en/about.html` `245`), `7` пунктов меню → `19+` hash-экранов + `6` HTML-маршрутов | Дублируются `workspace.html` и `en/workspace.html` (и `about.html` / `en/about.html`), **3** системы справки (`/about.html`, `/guide`, `#activity-help`/`#map-help`), **2** движка Ганта (`#plan/<id>` и `#offplan-gantt`), **5** пагинаторов, **4** карточки ИИ-промпта, **5** паттернов строк списка, хак `:has(.gantt-decision-form)` в `editor-dialog`. |
| Серверный веб-слой `second_brain/interfaces/web/` | **11** `.py` файлов (`2 268` строк, макс. модуль `planning_web.py` `513`, макс. функция `106`, fan-out `webserver.py` = `11 ≤ 12`, `0` нарушений в `test_architecture.py`) | Бэкенд уже чист после Волны 4, но есть локальная рассинхронизация: `16` строк ошибок отсутствуют в [web-messages.en.json](../second_brain/web-messages.en.json) (`14` `raise`/error-строк + `planning_web.py:249` `weeklyReviewError` и `okr_web.py:119` `closed_message` из `77` кириллических error/warning-литералов / `81` строки), хрупкие строковые якоря в [web_language.py](../second_brain/interfaces/web/web_language.py) и [intake_web.py](../second_brain/interfaces/web/intake_web.py), дублирование `.source-lines` HTML, неиспользуемый `/api/plan/resolution` и резервация префикса `/en/` (`intake_web.py:310-322`). |
| Тестовое покрытие и `tests/*.mjs` / E2E | `tests/*.mjs`: **22** файла (`3 062` строки), **`115/115`** pass (`3,5` с); `tests/browser/*.mjs`: **12** файлов (`1 872` строки); Python `unittest`: **`736`** OK (**`9` Chromium-тестов пропускаются** без `/opt/homebrew/bin` в `PATH`) | Прямые unit-импорты покрывают только **30/54** (`55,6%`) JS-модулей (**24/54** без прямых `.mjs`-тестов, включая `workspace.js`, `intake.js`, `teams.js`, `report-forms.js`, `gantt-okr*.js`, `batch.js`, `capture.js`). DOM-моки (`FakeElement` / `makeElement` / `class Element`) скопированы в `7` тест-файлах. |

### Уточнения по ключевым узлам

- **Подтверждённые 7 мёртвых CSS-селекторов (`0` упоминаний в `second_brain/` и `tests/`):** `.overview-maintenance .button` ([overview.css:110](../second_brain/web/overview.css)), `.project-brief-text` ([workspace.css:98](../second_brain/web/workspace.css)), `.work-stats.with-people` / `.with-people .work-stat` ([workspace.css:218-221](../second_brain/web/workspace.css)), `.okr-panel` / `.okr-panel .record-row:last-child` ([gantt.css:508-509](../second_brain/web/gantt.css)), `.okr-unlinked > summary` ([gantt.css:493](../second_brain/web/gantt.css)), `.gantt-tree-unlinked` ([gantt.css:130](../second_brain/web/gantt.css), [ui-polish.css:360](../second_brain/web/ui-polish.css)), `.report-raw` ([reports.css:78](../second_brain/web/reports.css), [ui-polish.css:228](../second_brain/web/ui-polish.css)).
- **Хрупкая связность HTML/CSS/тестов при рефакторинге:**
  - [tests/test_ui_phase5.py:99](../tests/test_ui_phase5.py) проверяет `GET /ui-polish.css` (`> 50` байт);
  - [tests/test_web_org.mjs:177-182](../tests/test_web_org.mjs) напрямую читает `workspace.css` и проверяет `.org-tree`, `.org-node-head`, `.org-breadcrumbs`, `.org-scope-bar` и `@media (max-width: 650px)`;
  - [tests/workspace-language.test.mjs:44,57-62](../tests/workspace-language.test.mjs) нерекурсивно сканирует `second_brain/web/*.js` и напрямую читает `en/workspace.html`;
  - [intake_web.py:310-324](../second_brain/interfaces/web/intake_web.py) и [web_language.py:116-126](../second_brain/interfaces/web/web_language.py) опираются на буквальные якоря `<div class="masthead-utilities">`, `<a class="about-home"`, `</head>` и `type="module" src="/`, а при `/en/...` отрезают ведущий сегмент `en/`, поэтому ни одна новая поддиректория кода в `second_brain/web/` не должна называться `en`.

**Главный вывод:** фронтенд уже стоит на правильной базе нативных ES-модулей (`0` SCC, `0` глобалов, чистый серверный слой `interfaces/web/`), поэтому бандлер не нужен; но без **архитектурных шлагбаумов в `node --test`, выноса `shared/` и `tokens.css`, демонтажа `ui-polish.css`, разбиения 4 монолитов и консолидации дублированных экранов и виджетов** каждая новая доработка UI будет умножать патчи, поломки `auto`-темы и слепые зоны тестов.

---

## 2. Волна 0 (быстрая победа): Очистка мёртвого кода, стилей и i18n-рассинхрона ✅ Выполнена (07.12.2026)

Волна 0 удалила очевидный мусор и закрыла верифицированные баги без изменения архитектуры модулей и без ломки существующих контрактов:

1. ✅ **Удалены `9` мёртвых ключей и `1` дубликат `"Убрать"` в [workspace-messages-en.js](../second_brain/web/workspace-messages-en.js):** `'Готовность плана · '`, `'Группировка задач'`, `'Имя или другое название'`, `'Карточка проекта ↗'`, `'Команды человека'`, `'Открыть строку в Obsidian ↗'`, `'Панель сбоку'`, `'Панель снизу'`, `'Создайте его в рабочей админке или через Codex.'` (осталось `1 553` уникальных ключа, `0` дубликатов).
2. ✅ **Удалены `7` мёртвых CSS-селекторов** из `overview.css`, `workspace.css`, `gantt.css`, `reports.css` и `ui-polish.css`.
3. ✅ **Исправлены `4` неопределённые, `2` неиспользуемые переменные и `--gantt-grid-line-color` в CSS/JS:**
   - в [workspace.css](../second_brain/web/workspace.css) заменены `--accent` → `--forest`, `--border` → `--work-stroke`, `--surface-alt` → `--surface-tint`, `--work-accent` → `--forest`;
   - удалены `--work-cream` ([workspace.css](../second_brain/web/workspace.css)) и `14` определений `--track-line` (`gantt.css`, `gantt-inspector.css`, `ui-polish.css`);
   - `--gantt-grid-line` переименован в `--gantt-grid-line-color` во всех **4** местах (`gantt.css`, `ui-polish.css` в dark и auto блоках, `gantt.js`), при сохранении `--gantt-grid-lines`.
4. ✅ **Закрыт дрейф `auto`-темы в [ui-polish.css](../second_brain/web/ui-polish.css) и [app.css](../second_brain/web/app.css):** блок `@media screen and (prefers-color-scheme: dark)` (`:root:not([data-theme="light"])`) синхронизирован 1:1 с `:root[data-theme="dark"]` (`200` селекторов, исправлены `143` недостающих активных селектора, `box-shadow` у `.gantt-layer-picker`, `border-color` у `.markdown-bar`), а `@media print` дополнен сбросом `:root:not([data-theme="light"])`.
5. ✅ **Закрыты `16` недостающих переводов ошибок в [web-messages.en.json](../second_brain/web-messages.en.json) и `weeklyReviewError` в [web_language.py](../second_brain/interfaces/web/web_language.py):** добавлен AST-тест паритета и HTTP-проверки в [tests/test_interface_language.py](../tests/test_interface_language.py).
6. ✅ **Сохранён `/api/plan/resolution` ([planning_web.py:351](../second_brain/interfaces/web/planning_web.py)) как внешний/MCP-совместимый HTTP-контракт** с полным HTTP-тестом `test_http_plan_resolution_contract_and_errors` (`200`/`400`/`404`/`409` + `vault_check`) в [tests/test_wave1_resolution_cascade.py](../tests/test_wave1_resolution_cascade.py).
7. ✅ **Вынесен общий тестовый DOM-мок [tests/helpers/dom-fake.mjs](../tests/helpers/dom-fake.mjs) и покрыт тестами [tests/dom-fake.test.mjs](../tests/dom-fake.test.mjs):** на него переведены все `7` целевых файлов (`ui-polish.test.mjs`, `gantt-present.test.mjs`, `gantt-detail.test.mjs`, `offplan-gantt.test.mjs`, `report-document.test.mjs`, `report-template-catalog.test.mjs`, `test_web_org.mjs`), а также исправлен baseline-тест в [tests/browser/markdown-editor.mjs:196](../tests/browser/markdown-editor.mjs) (чистая CommonMark-ссылка зависимости без `predecessor-id:`).

**Шлюз Волны 0 (пройден ✅):** `PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs` (`120/120` pass, `0` fail, `0` skipped), `PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v` (`739/739` pass, `0` fail, **`0` skipped** — все `9` Chromium E2E тестов выполнены), headless Chromium `auto`-theme check на `#overview`, `#plan/<id>`, `#okr?plan=<id>`, `#offplan-gantt`, `#reports` и `@media print` подтвердил 1:1 совпадение computed styles с `data-theme="dark"` и белый фон печати.

---

## 3. Волна 1: Архитектурные «шлагбаумы» (ratchet-тесты в `node --test tests/*.mjs`) ✅ Выполнена (07.12.2026)

По аналогии с [tests/test_architecture.py](../tests/test_architecture.py) и [tests/architecture_baseline.json](../tests/architecture_baseline.json), прежде чем резать монолиты и переносить файлы, вводим **нуль-зависимые шлагбаумы-храповики** на встроенных модулях Node (`node:test`, `node:assert/strict`, `node:fs/promises`, `node:path`) — выполнение `< 100 мс`:

### 3.1. Новый набор `tests/frontend-architecture.test.mjs` + `tests/frontend_architecture_baseline.json`

1. **Граф модулей и чистота глобалов:**
   - **0 SCC (циклов импорта):** алгоритм Тарьяна по всем относительным `./` и `../` ES-импортам в `second_brain/web/**/*.js`.
   - **0 записей в `window.*` / `globalThis.*`:** запрет любых глобальных побочных экспортов.
   - **Потолок `innerHTML`:** `<= 2` файла в baseline (`activity-help.js`, `relation-map-help.js`) → `0` после Волны 2; новые вхождения падают немедленно.
   - **Единый транспорт:** прямой вызов `fetch("/api/...")` разрешён только в `shared/api.js` (пока — [workspace.js](../second_brain/web/workspace.js)).
2. **Лимиты размера и длины функций (ratchet):**
   - **JS-файлы:** жёсткий лимит из [AGENTS.md](../AGENTS.md) `<= 650` строк и целевой потолок `<= 500` строк для логических модулей (для неразрезанных на момент Волны 1 монолитов — персональный потолок в `frontend_architecture_baseline.json`, который может **только уменьшаться**; словарь `workspace-messages-en.js` помечается как таблица данных до сплита в Волне 3).
   - **JS-функции:** `<= 150` строк (лёгкий токенизатор со счётчиком глубины скобок, игнорирующий строки/комментарии/регулярки) с baseline-картой текущих `19` крупных функций (против `17` в до-Волны-0 оценке), чтобы ни одна правка не дописывала код в `planningView` или `intakeViews`.
   - **CSS-файлы:** целевой потолок `<= 450` строк на файл (исключения baseline только для `gantt.css` `834` и `ui-polish.css` `738`, до Волны 0 — `837` и `580`, до Волн 2–3).
3. **Границы слоёв и fan-out:**
   - Модули будущего `shared/` (и текущие листовые примитивы `workspace-language.js`, `toast.js`, `theme.js`, `markdown-format.js`, `note-links.js`) имеют `0` импортов из доменных модулей и `app/`.
   - Доменные модули не импортируют корневой `workspace.js` / `app/workspace.js`.
   - Исходящий fan-out `workspace.js` и `gantt.js`: храповик от `23` / `16` к целевому потолку `<= 12` (остальные модули `<= 10`, после декомпозиции `<= 8`).
4. **CSS-храповики:**
   - Проверка всех `var(--token)` с индексацией **как CSS, так и JS** (`style.setProperty("--...")` и строковых `"var(--...)"` в `gantt.js` для `--depth`, `--gantt-title-col`, `--gantt-grid-lines`, `--gantt-grid-line` / `--gantt-grid-line-color`): `0` неопределённых `--*` и `0` объявленных `--*` без чтений без ложных срабатываний на `gantt.js`.
   - Потолок `!important` (**`24` объявления** в baseline: `19` в `@media print` и `5` вне печати; до Волны 0 — `25` объявлений, `6` вне печати → `0` вне `@media print` / `[hidden]` / `reduced-motion`, начиная со снятия единственного `.gantt-list-grid` в `gantt.css:419`), учёт raw hex-литералов вне `tokens.css` (`638` в baseline, до Волны 0 — `635` → снижение по волнам) и запрет мёртвых CSS-классов без упоминаний в HTML/JS/Python.
   - Запрет новых кросс-файловых патчей в `ui-polish.css` (`738` строк / `354` правил в baseline, до Волны 0 — `580` → `0` в Волне 2).
5. **Паритет HTML, ассетов, бэкенд-якорей и i18n:**
   - Все локальные `/foo.css` и `/foo.js` в HTML-файлах и в `interfaces/web/{intake_web,guide_web,web_language}.py` реально существуют в `second_brain/web/`, а все `./*.js` импорты и именованные экспорты разрешаются без ошибок.
   - При наличии `workspace.html` и `en/workspace.html` — проверка синхронности `<link>`, `[data-page]` и якорей `<div class="masthead-utilities">`, `type="module" src="/workspace.js"`.
   - Расширить [tests/workspace-language.test.mjs](../tests/workspace-language.test.mjs): рекурсивный обход `second_brain/web/**/*.js` (`53` рабочих модуля + словарь `workspace-messages-en.js`), проверка **нуля неиспользуемых ключей** в `enMessages` (`1 553` записи = `1 529` буквальных `uiText("...")` + точный `allowlist` из **`24`** динамических ключей: `19` в `relation-map.js` и `5` в `org-tree.js`, `0` мёртвых ключей), плюс нуль-зависимый тест паритета **`83`** кириллических диагностических литералов из `second_brain/interfaces/web/*.py` в [web-messages.en.json](../second_brain/web-messages.en.json).

### 3.2. Опциональный dev-only статический анализ (без бандлера и без зависимостей)

| Инструмент | Что проверяет | Соответствие [AGENTS.md](../AGENTS.md) и [pyproject.toml](../pyproject.toml) | Вердикт |
|---|---|---|---|
| **Встроенные ratchet-тесты (`tests/*.mjs`)** | `0` SCC, лимиты строк/функций, fan-out, слои, CSS `var(--*)`, HTML-якоря, i18n | `0` зависимостей, оффлайн (`~3,5` с), обязательный шлюз для всех | **Обязательное ядро (Волна 1)** |
| **TypeScript `checkJs` + JSDoc (`tsconfig.json`: `allowJs: true`, `checkJs: true`, `noEmit: true`)** | Контракты API/DTO и типы DOM-хелперов через `@typedef` / `@param` / `@returns` | Не добавляет шага сборки и не меняет `dependencies = []` / `Requires-Dist: None`; сейчас `tsc` не установлен локально | **Рекомендуется как опциональная dev-проверка** (аналог `mypy` для `shared/` и `gantt-axis`/`okr-values`) |
| **Biome (`biome.json`)** | Быстрый единый линт + форматтер JS и CSS в одном бинарнике | Без `node_modules`-дерева; бинарник не предустановлен | **Опционально локально** (не блокирующий CI/gate) |
| **ESLint + Stylelint** | Глубокие AST-плагины для JS/CSS | Требует тяжёлого `node_modules` и `package-lock.json` без бандлера | **Отклонено** (избыточно) |

*Правило в [AGENTS.md](../AGENTS.md):* добавить раздел фронтенд-инвариантов (лимит `<= 500` строк JS / `<= 450` CSS в пределах потолка `650`, функции `<= 150` строк, `0` SCC, `0` `window.*`, `0` новых `innerHTML`, `0` прямых `fetch()` вне `shared/api.js`, запрет папки `en/` для JS-модулей, обязательный прогон с `PATH="/opt/homebrew/bin:$PATH"`).

---

## 4. Волна 2: Общий слой (`shared/`), единая система токенов и демонтаж `ui-polish.css` ✅ Выполнена (07.12.2026)

Высокоэффективный проход по общим примитивам сжигает основную массу дублирования до нарезки крупных экранов:

### 4.1. Вынос `shared/` из IIFE `workspace.js` и дедупликация утилит

1. **Растворить `ui`-мешок из [workspace.js:52-158](../second_brain/web/workspace.js) в независимых ES-модулях (Layer 0/1 с `0` импортами из фич):**
   - `shared/dom.js`: `node`, `link`, `button`, `option`, `section`, `labelled`, `notice`, `pageHead`, `counted`, `svgIcon` — перевести на них `workspace.js`, `editor-dialog.js`, `toast.js`, `report-document.js`, `activity-help.js`, `relation-map-help.js` (с одновременной заменой последних `2` шаблонов `innerHTML` на DOM-сборку).
   - `shared/api.js`: `api(path, payload, vaultBinding)` + `randomRequestId(prefix)` (единый фолбэк при отсутствии `crypto.randomUUID()` для `6` модулей с прямым вызовом и `offplan-gantt.js` с уже имеющимся фолбэком — `7` модулей всего).
   - `shared/clipboard.js`: единые `copyText` + кнопка копирования с фолбэком (`execCommand` / ручной `<textarea>`), заменяющие 3 копии в [gantt.js:86-117](../second_brain/web/gantt.js), [report-document.js:340-377](../second_brain/web/report-document.js) и [overview-commands.js:34-92](../second_brain/web/overview-commands.js).
   - `shared/obsidian.js`: единый `obsidianOpenUrl(...)` вместо 4 несогласованных сборок в `workspace.js:328`, `gantt-detail.js:22`, `relation-map.js:60`, `record-document.js:57`.
   - `shared/date-format.js`: общие `Intl.DateTimeFormat(uiLocale, ...)` вместо 5 отдельных инстансов (`gantt-axis.js`, `gantt-cycle.js`, `reports.js`, `direction-states.js`, `inbox-activity.js`).
   - `shared/storage.js`: безопасная обёртка `readStorage` / `writeStorage` для `localStorage` и `sessionStorage` вместо 6 разрозненных `try/catch`.
   - `shared/conflict.js`: общий обработчик и баннер `409 ConflictError` вместо 12 копий в формах.
   - `shared/pager.js` и `shared/ai-prompt-card.js`: заготовка единых UI-виджетов для Волн 3–4.
2. **Убрать дублирование `.source-lines` HTML:** в `interfaces/web/` вынести общий фрагмент рендеринга `.source-lines` / `.source-line.highlight` / `#cited-line` из [intake_web.py:240-248](../second_brain/interfaces/web/intake_web.py) и [report_web.py:90-98](../second_brain/interfaces/web/report_web.py) в единый хелпер Python, а на клиенте (`workspace.js:430-442`) использовать общий `shared/source-lines.js`.

### 4.2. Единая система токенов (`tokens.css`) и демонтаж `ui-polish.css` (`580 → 0` строк)

1. **Создать `tokens.css` (~120 строк) и устранить дубль тёмной темы:**
   - Модернизировать [theme-init.js](../second_brain/web/theme-init.js) и [theme.js](../second_brain/web/theme.js), чтобы режим `auto` всегда вычислял и проставлял `document.documentElement.dataset.resolvedTheme = "dark" | "light"` (при сохранении `dataset.theme` для совместимости с [tests/browser/ui-phase5.mjs:62,76](../tests/browser/ui-phase5.mjs) и преференса в `localStorage`).
   - Тогда в `tokens.css` нужен **ровно один** блок `:root[data-resolved-theme="dark"]` вместо двойного дублирования `38` тёмных токенов в [app.css:45-128](../second_brain/web/app.css) и неполной копии в [ui-polish.css:501-562](../second_brain/web/ui-polish.css), а блок `@media print` (переносимый из [ui-polish.css:565-578](../second_brain/web/ui-polish.css)) должен сбрасывать `:root, :root[data-resolved-theme="dark"]` вместо `:root[data-theme="dark"]`, чтобы печать в режиме `auto` при тёмной теме ОС всегда оставалась на светлой бумаге.
   - Подключить `/tokens.css` и `/theme-init.js` на `/about.html`, `/guide` ([guide_web.py:199](../second_brain/interfaces/web/guide_web.py)) и `/source/*` ([intake_web.py:59](../second_brain/interfaces/web/intake_web.py)), **перенести `<script src="/theme-init.js"></script>` в `<head>` строго до `<link rel="stylesheet">`** во всех HTML-оболочках (`workspace.html`, `en/workspace.html`, `about.html`, `en/about.html`, `intake_web.py:58-60`, `guide_web.py:197-200`) для исключения FOUC, добавить `<meta name="theme-color">` в HTML-генераторы и **перевести на семантические переменные `tokens.css`** стили [about.css](../second_brain/web/about.css) (`29` raw hex + `--about-*`), [about-map.css](../second_brain/web/about-map.css) (`23` raw hex) и [guide.css](../second_brain/web/guide.css) (`4` raw hex, включая фон `<pre>` `#e9ede2`).
2. **Расширить шкалы токенов в `tokens.css`:**
   - к `41` базовому токену из `app.css:1-44` (`38` цветовых/поверхностных/теневых + `3` шрифтовых `--sans`, `--serif`, `--mono`) добавить шкалу отступов (`--space-1`..`--space-6`), радиусов (`--radius-sm/md/lg/pill` вместо `34` разных значений в `139` правилах), теней (`--shadow-sm`, `--shadow-elevated`), слоёв `z-index` (`--z-sticky: 2`, `--z-header: 10`, `--z-popover: 20`, `--z-toast: 40`) и типографики (убрать путаницу `--serif: var(--sans)` и локальное переопределение шрифтов в [gantt.css:13-14](../second_brain/web/gantt.css)).
   - Убрать дубли токенов `--work-ink`, `--work-moss`, `--work-stroke` в `workspace.css:1-5` и локальные прокси-токены в `ui-polish.css`.
3. **Расщепить [app.css](../second_brain/web/app.css) (`235` L) и удалить [ui-polish.css](../second_brain/web/ui-polish.css) (`580 → 0` строк) уже в Волне 2:**
   - Перенести токены и тёмную/print-логику в `tokens.css` (`~120` L), а базу из [app.css:129-235](../second_brain/web/app.css) (reset, a11y, masthead, кнопки, `.panel`, `.back-link`, `.source-lines`, `.source-line`) + `191` строку общих Phase-5 компонентов из `ui-polish.css` (поиск в шапке, `command-palette`, `toast-stack`) — в `base.css` (а `overview-attention` — в `overview.css`).
   - Перенести семантические цвета и тёмные правила напрямую через `var(--*)` в `tokens.css` и владеющие доменные CSS-файлы (`gantt.css`, `reports.css`, `relation-map.css`, `editor.css`).
   - Обновить `<link>` во **всех** точках вызова `app.css` / `ui-polish.css` на `/tokens.css` + `/base.css`: [workspace.html](../second_brain/web/workspace.html), [en/workspace.html](../second_brain/web/en/workspace.html), [about.html:9](../second_brain/web/about.html), [en/about.html:9](../second_brain/web/en/about.html) (чтобы [tests/test_about.py:105-118](../tests/test_about.py) не получал `404`), [intake_web.py:59](../second_brain/interfaces/web/intake_web.py) (`/source/*`), [guide_web.py:199](../second_brain/interfaces/web/guide_web.py) (`/guide`), а также синхронно обновить проверки: [tests/test_ui_phase5.py:99](../tests/test_ui_phase5.py) (`/ui-polish.css` → `/tokens.css` + `/base.css`), [tests/test_packaging.py:165,235](../tests/test_packaging.py) (`/app.css` → `/tokens.css` + `/base.css`) и [tests/test_mcp_server.py:197,206](../tests/test_mcp_server.py) (`/app.css` → `/base.css`).

**Шлюз Волны 2 (пройден ✅):** `ui-polish.css` и `app.css` удалены (`0` строк), `PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs` (`138/138` pass, `0` fail, `0` skipped, включая `tests/shared-utils.test.mjs`, `tests/frontend-architecture.test.mjs`, `tests/workspace-language.test.mjs`), `PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v` (`739/739` pass, `0` fail, `0` errors, `0` skipped — включая `test_about.py`, `test_packaging.py`, `test_mcp_server.py`, `test_ui_phase5.py`, `test_architecture.py` и все Chromium CDP E2E тесты), `.venv/bin/mypy second_brain` (`0` issues в `170` файлах), `0` `innerHTML`, `1` `fetch()` (`shared/api.js`), `0` неопределённых/неиспользуемых CSS-токенов.

---

## 5. Волна 3: Декомпозиция монолитных JS/CSS-модулей и расширение unit-покрытия ✅ (07.12.2026)

### 5.1. Волна 3а/3б ✅: Разбиение JS- и CSS-монолитов (файлы `≤ 500` JS / `≤ 450` CSS, функции `≤ 150` строк)

Каждая декомпозиция сохраняет внешние экспорты и прогоняется под всеми Node- и Chromium-тестами:

1. **[gantt.js](../second_brain/web/gantt.js) (`1 481` строк, `planningView` `1 358` L, `drawChart` `640` L) → 6 модулей:**
   - `gantt-view.js`: жизненный цикл (`AbortController`, `ResizeObserver`, `MutationObserver`, таймер полуночи, URL/hash-синхронизация);
   - `gantt-toolbar.js`: панель фильтров, OKR-область, зум/тайм-тревел (`2w/90d/year/fit/today`);
   - `gantt-board.js`: таблица строк/групп, ресайзер колонки, drag-and-drop дат;
   - `gantt-links.js`: SVG-слой стрелок зависимостей и легенда;
   - `gantt-inspector-host.js`: переключение бокового/нижнего инспектора и KPI-пилюли;
   - `gantt-present.js`: режим презентации (`?present=1`) и вычисление метрик.
2. **[offplan-gantt.js](../second_brain/web/offplan-gantt.js) (`788` строк, `offplanGanttView` `402` L, `renderTimeline` `250` L) → 4 модуля:**
   - `offplan-dialogs.js`: 4 модальные формы (`openPromoteDialog`, `openCreateKrTaskDialog`, `openIncludeProjectDialog`, `openLinkTaskDialog`) на едином `openEditorDialog({size: "compact"})`;
   - `offplan-suggestions.js`: панель кандидатов «Проекты и КР»;
   - `offplan-timeline.js`: рендер таймлайна поверх общих примитивов `gantt-axis.js` / `gantt-board.js` (устранение второго движка Ганта);
   - `offplan-view.js`: фильтры, URL-состояние и сборка экрана.
3. **[workspace.js](../second_brain/web/workspace.js) (`677` строк, `653` L IIFE, fan-out `23`) → тонкий маршрутизатор (`≤ 250` строк, fan-out `≤ 12`):**
   - `overview-page.js`: экран `#overview` и каталог `#records`;
   - `record-page.js`: карточка `#record/<id>`, `#new/<type>`, `#edit/<id>` и переключение `full`-режима;
   - `workspace.js`: только инициализация шапки/пикера разделов, регистрация `command-palette` / `theme` и таблица маршрутов (с выделением и защитой автозапуска `render()` из IIFE [workspace.js:25,676](../second_brain/web/workspace.js), например через явный `mountWorkspace()` + guard `typeof document !== "undefined"`, чтобы Node ESM-импорт в `tests/*.mjs` не обращался к `document` при загрузке модуля).
4. **Модули группы `300–650` строк (избавление от оставшихся функций `> 150` L):**
   - **[gantt-detail.js](../second_brain/web/gantt-detail.js) (`530` L, `rowInspector` `481` L)** → `gantt-detail-facts.js`, `gantt-detail-forms.js` (`readinessForm`, `textForm`, `dateForm`), `gantt-detail-panel.js`.
   - **[reports.js](../second_brain/web/reports.js) (`522` L, `reportsView` `470` L, `readIssue` `162` L)** → `reports-catalog.js`, `reports-issue.js`, `reports-template.js`, `reports-series.js`.
   - **[intake.js](../second_brain/web/intake.js) (`500` L, `intakeViews` `486` L, `intakeForm` `234` L)** → `intake-inbox.js`, `intake-review.js`, `person-page.js` (функция `person` `150` L переезжает к профилю человека).
   - **[relation-map.js](../second_brain/web/relation-map.js) (`447` L, `mountRelationMap` `379` L)** → `relation-map-source.js`, `relation-map-views.js`, `relation-map.js`.
   - **[report-forms.js](../second_brain/web/report-forms.js) (`407` L, `issueForm` `151` L)** → `report-draft-store.js`, `report-source-list.js`, `report-issue-form.js`.
   - **[teams.js](../second_brain/web/teams.js) (`381` L, `teamViews` `374` L)** → `teams-directory.js`, `team-detail.js`, `team-context.js` (переиспользует `shared/pager.js`).
   - Отдельные функции > 150 L в малых файлах разбить на 2–3 чистые функции рендера/состояния каждая: в **Волне `3а`** — [gantt-okr.js](../second_brain/web/gantt-okr.js) (`boardPage` `217` L / `draw` `199` L); в **Волне `3б`** — [project-activity.js](../second_brain/web/project-activity.js) (`activityCatalog` `237` L), [project-participation.js](../second_brain/web/project-participation.js) (`planProjects` `150` L), [batch.js](../second_brain/web/batch.js) (`batchViews` `219` L), [command-palette.js](../second_brain/web/command-palette.js) (`mountCommandPalette` `216` L).
5. **[workspace-messages-en.js](../second_brain/web/workspace-messages-en.js) (`1 566` строк):**
   - Разбить словарь переводов на доменные карты (`messages/common.en.js`, `messages/gantt.en.js`, `messages/intake-people.en.js`, `messages/reports.en.js`, `messages/overview-map.en.js`), оставив `workspace-messages-en.js` тонким индексом ре-экспорта `export const enMessages = {...}` — полная совместимость с [workspace-language.js](../second_brain/web/workspace-language.js) и [tests/workspace-language.test.mjs](../tests/workspace-language.test.mjs) в Волне 3 (перенос в `shared/` — в Волне 4).
6. **Декомпозиция CSS-монолитов (`≤ 450` строк/файл):**
   - **Подволна `3а` (владеет `gantt.css`, `gantt-inspector.css` → `gantt-panels.css`, `gantt-layers.css` и `okr.css`):** разделить [gantt.css](../second_brain/web/gantt.css) (`837` L) + [gantt-inspector.css](../second_brain/web/gantt-inspector.css) (`122` L) + [gantt-layers.css](../second_brain/web/gantt-layers.css) (`47` L) на **3** тематических файла `≤ 450` строк каждый:
     - `gantt.css` (`~415–440` L `≤ 450` L): таймлайн, полосы, стрелки, легенда (`gantt.css:1-288, 293-309`), адаптивные правила (`409-456` с объединением дублированных `@media (max-width: 600px)` и снятием non-print `!important` со строки `420` `.gantt-list-grid`), **с явным сохранением `gantt.css:689-706` (`.gantt-grid`, `.gantt-axis-months`)**, `@media print` (`791-837`, сохраняя все `17` `!important` на `15` строках `808–835`), минус мёртвый `.gantt-tree-unlinked`; после перевода цветов на `tokens.css` и добавления `.offplan-*` (`26` L в `3б`) укладывается в `≤ 450` L;
     - `gantt-panels.css` (`~335` L `≤ 350` L): объединяет [gantt-inspector.css](../second_brain/web/gantt-inspector.css) (`122` L), [gantt-layers.css](../second_brain/web/gantt-layers.css) (`47` L) и секции инспектора/деталей/цикла/бокового дока из `gantt.css:289-292, 310-408, 458-490, 755-789` (`171` L);
     - `okr.css` (`~245` L `≤ 450` L): таблицы и формы OKR и каталог активности из `gantt.css:492-688, 707-753` (`244` L за вычетом `2` мёртвых селекторов `.okr-unlinked > summary`, `.okr-panel*` + токенные тёмные правила), со снятием non-print `!important` на строке `575` (`.okr-form [hidden]` после унификации скрытия).
   - **Подволна `3б` (эксклюзивно владеет `workspace.css`, `<link>` в `workspace.html` / `en/workspace.html`, а также — строго после слияния `3а` — переносом `.offplan-*` и финализацией `tests/frontend_architecture_baseline.json`):** [workspace.css](../second_brain/web/workspace.css) (`356` L) расщепить на: общие правила оболочки/списков/кнопок (дополняют созданный в Волне 2 `base.css`), `intake-people.css` (~220–240 L: формы входящих, `batch`, `people`, `org-tree`, с обновлением пути в [tests/test_web_org.mjs:177-182](../tests/test_web_org.mjs)) и перенос секции `.offplan-*` ([workspace.css:331-356](../second_brain/web/workspace.css), `26` L) в `gantt.css` после слияния `3а`, с обновлением `<link>` в `workspace.html` / `en/workspace.html` (`/gantt-inspector.css` + `/gantt-layers.css` → `/gantt-panels.css` + `/okr.css`, удаление `/workspace.css` → `/intake-people.css`) и обновлением `tests/frontend_architecture_baseline.json` — исключает конфликт записи между `3а` и `3б`.

### 5.2. Волна 3в ✅: Расширение прямого unit-покрытия `tests/*.mjs` (`30/54 → 97/97 = 100.0%`, строго после слияния `3а + 3б`)

Используя расширенный общий [tests/helpers/dom-fake.mjs](../tests/helpers/dom-fake.mjs) (с регрессиями в [tests/dom-fake.test.mjs](../tests/dom-fake.test.mjs)), добавлены поведенческие модульные `.mjs`-тесты для всех ранее непокрытых модулей across all 3 domains (`13` новых файлов и `5` расширенных, с автоматической проверкой `findDirectUnitCoverage` ≥ `85%` в [tests/frontend-architecture.test.mjs](../tests/frontend-architecture.test.mjs) и [tests/frontend_architecture_baseline.json](../tests/frontend_architecture_baseline.json)):
- **Ядро, диалоги и справка:** роутер `workspace.js` / `workspace-chrome.js` / `workspace-navigation.js`, `overview-page.js` / `record-page.js` / `record-editor.js`, `editor-dialog.js` (dirty-guard, `Esc`, `Cmd/Ctrl+S`, `size: "full" | "compact"`, singleton lock, `trigger` focus restore), `document-form.js` (`409` diff/auto-merge, `inert`/`aria-busy`), `markdown-editor.js`, `language-switch.js`, `theme-init.js`, `activity-help.js`, `relation-map-help.js`.
- **Входящие, люди, обзор и карта:** `intake.js`, `intake-inbox.js`, `intake-review.js`, `batch.js`, `capture.js` (вкл. `bindPasteListener`), `person-page.js`, `teams.js`, `teams-directory.js`, `team-detail.js`, `team-context.js`, `org-tree.js`, `inbox-activity.js`, `direction-states.js`, `project-updates.js`, `vault-check.js`, `relation-map.js` / `relation-map-source.js` / `relation-map-views.js`.
- **OKR, зависимости, Гант, offplan и отчёты:** `gantt-okr*.js`, `gantt-dependencies.js`, `gantt-detail-*.js`, `gantt-scope.js`, `gantt-work-events.js`, `gantt-snapshot.js`, `gantt-cycle.js`, `gantt-board.js`, `gantt-links.js`, `gantt-toolbar.js`, `gantt-inspector-host.js`, `gantt-view.js`, `gantt-present.js`, `offplan-*.js`, `project-activity.js`, `reports-*.js`, `report-*.js`.

**Шлюз Волны 3 (пройден ✅: `3а` `69908119` + `3б` `1d54093b` + `3в` зафиксировано на `main`):** `103` JS-файла (`97` логических модулей `≤ 500` L + `6` словарей в `messages/*.en.js` и `workspace-messages-en.js`), `14` CSS-файлов `≤ 404` L (`≤ 450` L), `0` функций `> 150` строк, `workspace.js` `131` L (fan-out `12 ≤ 12`), `gantt.js` `36` L (fan-out `7 ≤ 12`), доменные fan-out `≤ 8`, `0` SCC, `0` записей `window.*`, `0` `innerHTML`, `1` `fetch()` (`shared/api.js`), прямое unit-покрытие JS-модулей **`97 / 97` (`100.00%`, порог `≥ 85%`)**, `node --test tests/*.mjs` (`196/196`), `unittest` (`739/739`, `0` skipped) и `mypy` (`0` issues in `170` files) проходят на 100%.

---

## 6. Волна 4 ✅ (07.12.2026): Доменные поддиректории, консолидация UI и синхронизация HTML/бэкенда

### 6.1. Целевая доменная структура `second_brain/web/`

Так как [intake_web.py:310-322](../second_brain/interfaces/web/intake_web.py) отдаёт поддиректории без настройки роутинга, а [pyproject.toml:160](../pyproject.toml) упаковывает `web/**`, переносим плоские JS/CSS-модули в доменные папки (по одному домену на коммит, **строго без папки `en/`** — она зарезервирована сервером для английского HTML-префикса):

```text
second_brain/web/
  workspace.html        # единый параметризуемый шаблон (через web_language.py; en/workspace.html удаляется)
  about.html            # статическая справка (+ en/about.html до унификации)
  theme-init.js         # классический <script> в <head> ДО <link rel="stylesheet"> (FOUC-защита)
  language-switch.js    # инжектится web_language.py в server-rendered HTML
  workspace.js          # тонкий entrypoint (<script type="module" src="/workspace.js"> → app/workspace.js)
  tokens.css            # [1] единые переменные цветов, отступов, радиусов, теней, z-index + dark-тема
  base.css              # [2] reset, a11y, masthead, кнопки, панели, .list-row, .pager, .toast-stack, .command-palette
  shared/               # Layer 0/1 (0 импортов из доменов): dom.js, api.js, i18n.js (из workspace-language.js),
                        # clipboard.js, obsidian.js, date-format.js, storage.js, conflict.js, pager.js,
                        # ai-prompt-card.js, toast.js, theme.js, editor-dialog.js, document-form.js,
                        # markdown-format.js, markdown-editor.js, note-links.js, record-document.js,
                        # report-document.js, source-lines.js, editor.css [3],
                        # messages/{common,gantt,intake-people,reports,overview-map}.en.js
  app/                  # workspace.js (роутер ≤ 250L), workspace-navigation.js, command-palette.js,
                        # overview-page.js, record-page.js
  gantt/                # gantt-view.js, gantt-toolbar.js, gantt-board.js, gantt-links.js,
                        # gantt-inspector-host.js, gantt-present.js, gantt-axis.js, gantt-rows.js,
                        # gantt-tree.js, gantt-layers.js, gantt-scope.js, gantt-cycle.js,
                        # gantt-dependencies.js, gantt-work-events.js, gantt-detail-*.js,
                        # offplan-*.js, gantt-okr*.js, project-activity.js, project-participation.js,
                        # gantt.css [4], gantt-panels.css [5], okr.css [6]
  reports/              # reports-*.js, report-draft-store.js, report-source-list.js,
                        # report-issue-form.js, report-template-changes.js, reports.css [7]
  intake/               # intake-inbox.js, intake-review.js, batch.js, capture.js, intake-people.css [8]
  people/               # teams-*.js, org-tree.js, person-page.js
  overview/             # overview-attention.js, overview-commands.js, overview-folders.js,
                        # direction-states.js, inbox-activity.js, project-updates.js, vault-check.js,
                        # overview.css [9]
  map/                  # relation-map*.js, relation-map.css [10]
  docs/                 # about.css [11] (слияние about.css + about-map.css + guide.css на токенах tokens.css)
```

*(Корневые `/workspace.js`, `/theme-init.js`, `/language-switch.js` остаются доступны по корневому URL для сохранения контракта `intake_web.py` и `web_language.py`. При переносе `workspace-language.js` → `shared/i18n.js` и словарей в `shared/messages/*.en.js` корневой шим `workspace-messages-en.js` удаляется с синхронным обновлением [tests/workspace-language.test.mjs:7-13,45](../tests/workspace-language.test.mjs) и всех `21` оставшегося файла `tests/*.mjs` — с учётом переноса JS-модулей в доменные поддиректории обновляются относительные импорты во всех `22` файлах `tests/*.mjs`: `workspace-language.test.mjs`, `test_web_org.mjs` и остальных `20` файлах из раздела 6.2.4.)*

### 6.2. Консолидация пользовательского интерфейса (UI Consolidation)

1. **Экраны и навигация:**
   - **Единые `2` точки справки вместо `3` разрозненных систем:** статическая обзорная страница `/about.html` + единый серверный справочник `/guide` ([guide_web.py](../second_brain/interfaces/web/guide_web.py)). Разрозненные SPA-маршруты `#activity-help` ([activity-help.js](../second_brain/web/activity-help.js)) и `#map-help` ([relation-map-help.js](../second_brain/web/relation-map-help.js)) сворачиваются в разделы `/guide` и компактные встроенные контекстные подсказки без отдельных SPA-маршрутов, что удаляет `activity-help.css` (`88` L) и последние `2` случая `innerHTML`. Страницы `/about.html`, `/guide` и `/source/*` переводятся на `tokens.css` + `theme-init.js` (с миграцией `about.css`, `about-map.css`, `guide.css`).
   - **Единый Гант (`#plan/<id>` + `#offplan-gantt`):** перевести `#offplan-gantt` на общие компоненты таймлайна, оси, зума и цветовых состояний `gantt/`, сделав его режимом внутри каталога и выбора плана «Проекты и Гант» (при **полном сохранении URL-хэша `#offplan-gantt`** и существующих сценариев).
   - **Единый шаблон `workspace.html` при сохранении `/en/workspace.js`:** устранить 100%-ное дублирование `workspace.html` и `en/workspace.html` (`50 + 50` L) за счёт единого шаблона и подстановки переводов в [web_language.py](../second_brain/interfaces/web/web_language.py) (и убрать `"workspace.html"` из поиска `web_dir / "en"` в [intake_web.py:315-316](../second_brain/interfaces/web/intake_web.py)), **но сохранить** перезапись `type="module" src="/"` → `type="module" src="/en/"` в [intake_web.py:322](../second_brain/interfaces/web/intake_web.py). Это сохраняет изоляцию ES-модулей (`workspace-language.js:3`) и ETag-кэша между `ru`/`en` вкладками и не ломает [tests/test_interface_language.py:49](../tests/test_interface_language.py); синхронно обновляются [tests/workspace-language.test.mjs:57-62](../tests/workspace-language.test.mjs) и [tests/test_packaging.py:162,236](../tests/test_packaging.py). Аналогично при слиянии `about.css` + `about-map.css` + `guide.css` в `docs/about.css` обновить `<link>` в [about.html:10-11](../second_brain/web/about.html), [en/about.html:10-11](../second_brain/web/en/about.html) и [guide_web.py:199](../second_brain/interfaces/web/guide_web.py), а при унификации `about.html` / `en/about.html` (с удалением `en/about.html` с диска) обновить [tests/test_translated_help.py:38-40](../tests/test_translated_help.py) наряду с [tests/test_about.py:105-118](../tests/test_about.py).
   - **Чёткое разграничение 3 видов поиска:** `Cmd/Ctrl+K` (`command-palette.js`) — глобальный быстрый переход через FTS5 `/api/search`; `#records` — фильтрация и обзор карточек по типу/направлению; `#map` — граф связей и проверка оснований.
2. **Виджеты и паттерны:**
   - **`openEditorDialog({size: "full" | "compact"})`:** добавить явный вариант `compact` (`max-width: 36rem`) в [editor-dialog.js](../second_brain/web/editor-dialog.js) и [editor.css](../second_brain/web/editor.css). Это полностью удаляет CSS-хак `:has(.gantt-decision-form)` ([gantt-inspector.css:107](../second_brain/web/gantt-inspector.css)) и стилизацию 1-полевых модалок через `.plan-project-form` в [offplan-gantt.js](../second_brain/web/offplan-gantt.js), объединяя 13 вызовов `openEditorDialog` под одним `.dialog-form`.
   - **Унификация 4 повторяющихся виджетов:** `5` пагинаторов (`.intake-pager`, `.batch-pager`, `.rm-pager`, `.activity-pages`, «Показать ещё») → единый `.pager`; `3` блока копирования → `.copy-box`; `4` карточки промптов для Codex (`.batch-start`, `.overview-commands`, `.report-prompt`, `.report-schedule`) → единая `.ai-prompt-card`; `5` паттернов строк списка (`.record-row`, `.team-item`, `.activity-row`, `.report-row`, `.rm-row`) → единая `.list-row`.
   - **Единые обратная связь, загрузка и пустые состояния:** убрать хак скрытия `.gantt-status:not(:has(.field-error))` ([ui-polish.css:273](../second_brain/web/ui-polish.css)), **сохранив DOM-узел `.gantt-status` для вывода `.field-error`** (требуется в [tests/browser/ui-phase5.mjs:188-209](../tests/browser/ui-phase5.mjs)); статусные подтверждения направлять в `showToast()` + единый `<div role="status" class="sr-only">`, а ошибки/конфликты — в `.notice` / `.field-error`; унифицировать `.loading-state` и `.empty-state`.
3. **Токены и адаптивная сетка:**
   - Свести **30** разрозненных `@media`-ширин (`370px..1480px`) к **4 каноническим порогам**: `480px` (узкий смартфон), `680px` (мобильная одноколоночная форма/таблица — с обновлением регекса в [tests/test_web_org.mjs:182](../tests/test_web_org.mjs)), `900px` (планшет и табы инспектора), `1200px` (полноразмерная шапка и боковой инспектор).
   - Сжать **14** CSS-файлов (`3 101` строка) до **11** тематических файлов (`≤ 450` строк каждый): `tokens.css`, `base.css`, `shared/editor.css`, `gantt/gantt.css`, `gantt/gantt-panels.css`, `gantt/okr.css`, `reports/reports.css`, `intake/intake-people.css`, `overview/overview.css`, `map/relation-map.css`, `docs/about.css`.
4. **Синхронизация бэкенда (`second_brain/interfaces/web/`) и сопряжённых тестов:**
   - Подключить оставшиеся 5 модулей (`guide_web.py`, `okr_web.py`, `report_web.py`, `web_language.py`, `work_control.py`) в строгий блок `[tool.mypy.overrides]` в [pyproject.toml](../pyproject.toml), чтобы `100%` `interfaces/web/` проверялось под `disallow_untyped_defs = true`.
   - Стили страниц `/guide`, `/about.html` и `/source/*` перевести на общие `tokens.css` + `base.css` (в Волне 2), а документационные стили — на `docs/about.css` (в Волне 4).
   - **Обязательный реестр синхронизируемых путей (Волны 2–4):** [intake_web.py:59,315-316](../second_brain/interfaces/web/intake_web.py), [guide_web.py:199](../second_brain/interfaces/web/guide_web.py) (Волна 2: `/app.css` → `/tokens.css` + `/base.css`; Волна 4: `/guide.css` → `/docs/about.css`), [about.html:9-11](../second_brain/web/about.html) и [en/about.html:9-11](../second_brain/web/en/about.html) (Волна 2: `/app.css` → `/tokens.css` + `/base.css`; Волна 4: `/about.css` + `/about-map.css` → `/docs/about.css`), [tests/test_about.py:105-118](../tests/test_about.py), [tests/test_translated_help.py:38-40](../tests/test_translated_help.py), [tests/test_packaging.py:162-165,235-236](../tests/test_packaging.py) (`en/workspace.html`, `app.css`, `gantt.js`), [tests/test_mcp_server.py:197,206](../tests/test_mcp_server.py) (`/app.css`), [tests/test_teams_web.py:124](../tests/test_teams_web.py) (`/org-tree.js` → `/people/org-tree.js` и `/en/people/org-tree.js`), [tests/test_ui_phase5.py:99](../tests/test_ui_phase5.py) (`/ui-polish.css`), [tests/test_web_org.mjs:5-10,177-182](../tests/test_web_org.mjs) (`org-tree.js` → `people/org-tree.js` и `workspace.css` → `intake/intake-people.css`), [tests/workspace-language.test.mjs:7-13,45,57-62](../tests/workspace-language.test.mjs) и относительные импорты в **`20` остальных файлах `tests/*.mjs`** (итого все `22` файла `tests/*.mjs` в Волне 4).

**Шлюз Волны 4 (пройден ✅ `07.12.2026`: W4.1 `de0ba93` → W4.2 `2b33ec0` → W4.3 `040eaf4` → W4.4 на `main`):** `114` файлов в `second_brain/web/` (`0` файлов в `en/`, единые `workspace.html` `49` L и `about.html` `249` L с динамическим переводом в [web_language.py](../second_brain/interfaces/web/web_language.py) / [html_en.py](../second_brain/interfaces/web/html_en.py)); `101` JS (`96` логических модулей `≤ 479` L, `0` исключений функций/fan-out + `5` словарей в `shared/messages/*.en.js`, `gantt.en.js` `666` L); ровно **`11`** канонических CSS-файлов (`2 439` L, пик `gantt/gantt.css` `397 ≤ 450` L) и **`4`** канонических брейкпоинта (`480/481`, `680/681`, `900/901`, `1200/1201` px); `2` точки справки (`/about.html`, `/guide`); прямое unit-покрытие `96 / 96` (`100%` ≥ `85%`); строгий `mypy` на `100%` `second_brain/interfaces/web/` (`0` issues); `Requires-Dist: None`, `node --test`, `unittest` (включая `9` Chromium E2E со стабильным `--disable-extensions`) и `mypy` проходят с `0` ошибок и `0` пропусков.

---

## 7. Матрица оркестрации по моделям (`swarm` / `/teamwork`)

### Техническая особенность запуска

- Для точного назначения моделей **Gemini 4 Neon (XHigh)** и **Gemini 4 Carbon (High)** координатор запускает воркеров через `/teamwork` / `swarm` с явным выбором модели и режимом разделяемой среды (`workspace: "share"` для независимых подзадач).
- **Правило последовательности:** волны `0 → 1 → 2 → 3 → 4` выполняются **строго последовательно** с фиксацией коммита и прохождением шлюза приёмки после каждой волны. Параллельное исполнение безопасно **только** для независимых доменов/тестов внутри **Волны 3** (`workspace: "share"`, последовательное слияние координатором) и для read-only ревьюера.
- **Обязательное окружение для всех шлюзов:** команды `node --test tests/*.mjs` и `python3 -m unittest discover -s tests -v` должны запускаться с `PATH="/opt/homebrew/bin:$PATH"`, чтобы в Python-тестах не было тихих пропусков (`skipped=9` для `tests/browser/*.mjs` в Chromium CDP).

### Назначение моделей по волнам

| Волна / подволна | Роль воркера | Рекомендуемая модель | Режим выполнения | Шлюз приёмки (gate) |
|---|---|---|---|---|
| **Волна 0 ✅** (мёртвые ключи/CSS, баг `auto`-темы, `--gantt-grid-line-color`, `16` переводов `web-messages.en.json`, `dom-fake.mjs` + `dom-fake.test.mjs`, `/api/plan/resolution` HTTP-тест, `markdown-editor.mjs` fix) | `fe-cleanup` | **Gemini 4 Neon (XHigh)** | Последовательно (`inherit`) | Пройдено: `node --test tests/*.mjs` (`120/120`), `unittest` (`739/739`, `0` skipped) |
| **Волна 1 ✅** (`gantt.css:419` `!important` снят, `tests/frontend-architecture.test.mjs` + `frontend_architecture_baseline.json`, JS+CSS `var(--*)` `66/66`, `24` allowlist i18n + `83` server diagnostics в `workspace-language.test.mjs`, `AGENTS.md`, `tsconfig.json`) | `fe-arch-guards` | **Gemini 4 Neon (XHigh)** | Последовательно (`inherit`) | Пройдено: шлагбаум зелёный на baseline и ловит все искусственные нарушения (SCC, размер, `var(--*)`, `!important`, dead CSS, глобалы, `innerHTML`, `fetch`, i18n) |
| **Волна 2 ✅** (`shared/*` примитивы, `tokens.css` + `base.css` из `app.css`, `resolvedTheme` + `about`/`guide`/`source`, снос `ui-polish.css`, `source_html.py`) | `fe-core-tokens` | **Gemini 4 Neon (XHigh)** | Последовательно (`inherit`) | Пройдено: `node --test` (`138/138`), `unittest` (`739/739`, `0` skipped), `mypy` (`0` issues), `0` `innerHTML`, `fetch()` только в `shared/api.js` |
| **Волна 3а ✅** (`69908119`: декомпозиция `gantt.js`, `offplan-gantt.js`, `gantt-detail.js`, `gantt-okr.js`, сплит CSS на `gantt.css`/`gantt-panels.css`/`okr.css`) | `fe-decomp-gantt` | **Gemini 4 Neon (XHigh)** | Последовательно (`3а → 3б`) | Пройдено: файлы `≤ 500` JS / `≤ 450` CSS, функции `≤ 150` L, `gantt.js` `36` L (fan-out `7 ≤ 12`), `0` SCC, `@media print` сохранён |
| **Волна 3б ✅** (`1d54093b`: декомпозиция `workspace.js`, `reports.js`, `intake.js`, `relation-map.js`, `report-forms.js`, `teams.js`, `project-activity.js`, `project-participation.js`, `batch.js`, `command-palette.js`, `workspace-messages-en.js`, сплит `workspace.css` + HTML + `.offplan-*` + baseline JSON) | `fe-decomp-views` | **Gemini 4 Carbon (High)** | Последовательно с `3а` | Пройдено: `workspace.js` `131` L (fan-out `12 ≤ 12`), `14` CSS `≤ 404` L, все функции `≤ 150` L, `workspace-language.test.mjs` зелёный |
| **Волна 3в ✅** (расширение `dom-fake.mjs`, прямое покрытие `97/97 = 100.0%` в `tests/*.mjs`, автоматический шлагбаум `>= 85%` в `frontend-architecture.test.mjs`) | `fe-test-expand` | **Gemini 4 Carbon (High)** | **Строго после слияния `3а + 3б`** | Пройдено (`3а` `69908119`, `3б` `1d54093b`, `3в` зафиксировано на `main`): `97/97` (`100.0%`), `node --test` (`196/196`), `unittest` (`739/739`, `0` skipped), `mypy` (`0` issues) |
| **Волна 4 ✅ (07.12.2026)** (`de0ba93`, `2b33ec0`, `040eaf4`, W4.4 на `main`: доменные папки `shared/`/`app/`/`gantt/`/..., UI-виджеты, `2` точки справки, `#offplan-gantt`, единый `workspace.html` / `about.html`, `11` CSS `≤ 397` L, `4` брейкпоинта, 100% строгий `mypy` `interfaces/web/`) | `fe-ui-consolidate` | **Gemini 4 Neon (XHigh)** | Последовательно (`W4.1 → W4.4`) | Пройдено: `0` SCC, нет `en/`, `96/96` (`100%`) unit-покрытие, `node --test`, `unittest` (`0` skipped, Chromium E2E с `--disable-extensions`), `mypy` (`0` issues) |
| **Контрольная приёмка** (аудит диффа после Волн 2, 3 и 4) | `reviewer` | **Gemini 4 Neon (XHigh)** | Read-only (`inherit`) | Соответствие [AGENTS.md](../AGENTS.md), барьеру `People/`, `Requires-Dist: None`, `0` регрессий |

---

## 8. Целевые метрики результата

| Метрика | Сейчас (baseline) | Цель после Волн 0–4 |
|---|---|---|
| JS-модули `> 650` строк (и в корне `second_brain/web/`) | `4` монолита (`54` плоских JS в корне) | `0` файлов `> 500` L (кроме словарей); в корне только совместимые точки входа |
| Функции `> 150` строк в JS | `17` (+2 по `150` L; пик `1 358` L) | `0` функций `> 150` строк (под защитой `frontend-architecture.test.mjs`) |
| Fan-out `workspace.js` / `gantt.js` | `23` / `16` | `≤ 12` (для доменных модулей `≤ 8`) |
| Записи `window.*` / циклы (SCC) / `innerHTML` | `0` / `0` / `2` файла | `0` / `0` / `0` |
| `ui-polish.css` и кросс-файловые CSS-патчи | `580` строк (`67,1%` патчей), баг `auto`-темы (`144` пропущенных селектора) | `0` строк (файл удалён), единый атрибут темы в `tokens.css` |
| CSS-файлы, размер и `!important` | `14` файлов (`3 101` L, пик `837`), `25` `!important`-объявлений (`22` строки: `19/17` print, `6/5` non-print) | **`11`** тематических файлов (`≤ 450` L каждый), `0` non-print `!important` (кроме `[hidden]` / `reduced-motion`) при сохранении `@media print` |
| Дефекты токенов и мёртвые CSS-классы | `4` undef (`7` чисто-CSS), `2` unused (`3` чисто-CSS с `--gantt-grid-line`), `635` hex, `7` dead классов | `0` undef, `0` unused, `0` dead классов, raw hex сведены в `tokens.css` |
| Брейкпоинты `@media` | `30` произвольных ширин (`370..1480px`) | `4` канонических порога (`480 / 680 / 900 / 1200 px`) |
| Дублирующиеся UI-подсистемы | `3` справки, `2` Ганта, `5` пагинаторов, `4` AI-карточки, `5` строк списков, `:has()`-хак модалки | Единый Гант-движок, **`2` согласованные точки справки** (`/about.html` + `/guide`), общие `.pager`, `.ai-prompt-card`, `.list-row`, `openEditorDialog(size)` |
| Прямое покрытие JS-модулей в `tests/*.mjs` | `30 / 54` (`55,6%`) | `≥ 85%` (с общим `tests/helpers/dom-fake.mjs`) |
| i18n-паритет (JS + `web-messages.en.json`) | `9` мёртвых ключей JS, `16` пропусков в бэкенде (`77` литералов / `81` строка) | `0` мёртвых ключей (`allowlist` `24` динамических ключей), `100%` покрытие строк `interfaces/web/` |
| Среда, сборка и упаковка колеса | `dependencies = []`, `Requires-Dist: None`, без бандлера | Сохранены на 100% (`test_packaging.py` + `node --test` зелёные) |

---

## 9. Зафиксированные решения и предусловие старта

1. **Технологические ограничения неизменны:** сохраняются `dependencies = []` и `Requires-Dist: None` ([pyproject.toml](../pyproject.toml)), отсутствие сборщика/бандлера, тестирование на голом Node ESM (`node --test tests/*.mjs`), запрет прямого чтения `People/` и `Settings/Owner.md` и резервация префикса `/en/` для HTML-роутинга в [intake_web.py:310-322](../second_brain/interfaces/web/intake_web.py).
2. **Обязательный E2E-контур в шлюзах:** все прогоны приёмки выполняются с `PATH="/opt/homebrew/bin:$PATH"`, чтобы `9` браузерных тестов Chromium CDP (`tests/browser/*.mjs`) выполнялись полностью без `skipped`.
3. **Статус выполнения:** Волны 0–4 завершены, верифицированы и зафиксированы на `main` (`status: completed`). Все технологические ограничения и архитектурные храповики сохраняются в `tests/frontend-architecture.test.mjs`, `tests/workspace-language.test.mjs` и `tests/test_architecture.py`.
