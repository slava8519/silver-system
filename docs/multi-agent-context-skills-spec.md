---
type: doc
schema_version: 1
updated: 2026-12-31
status: implemented
---

# ТЗ. Мультиагентный режим работы и двухслойная библиотека ситуативных навыков Second Brain

[1. Границы и язык](#r1) · [2. Мультиагентная архитектура и Handoff](#r2) · [3. Веб-исследование, двухслойная библиотека и миграция навыков](#r3) · [4. Дальнейшее развитие: узкие языковые аддоны](#r4) · [5. Доработки `second-brain` и план валидации](#r5)

**Статус документа и опора на кодовую базу.** Настоящее техническое задание подготовлено на базе ревизии `3e2cc74` ([дорожная карта](../ROADMAP.md), [план следующей сессии](../NEXT-SESSION.md), [правила проекта](../AGENTS.md)). В каждом разделе документа явно разграничены:
1. **Подтверждённое текущее состояние** — фактически проверенные файлы, символы, константы и пробелы в репозитории на `3e2cc74`.
2. **Согласованные требования (`R1–R5`)** — продуктовые инварианты, барьеры приватности (`People/`, `Settings/Owner.md`), изоляция `R3.4` и ограничения контракта [ситуативных навыков v1](context-skills-contract.md).
3. **Проектные предложения** — целевая мультиагентная архитектура, проекты универсальных и ситуативных навыков, будущие правки `.agents/skills/` и доработки `second_brain` CLI / MCP / Web UI.

---

<a id="r1"></a>
## 1. Границы результата, ограничения изменений и языковой стандарт (R1)

### 1.1. Строгие границы изменений текущего этапа
- **Единственный создаваемый артефакт:** `docs/multi-agent-context-skills-spec.md` (настоящее ТЗ).
- **Запрет изменений кода и навыков на этапе ТЗ:** исходный код `second_brain/`, пакет `gateway/`, существующие универсальные навыки `.agents/skills/`, тесты `tests/`, генераторы `examples/`, лабораторный стенд `lab/` и все ранее созданные документы в `docs/` и корне репозитория (`AGENTS.md`, `ROADMAP.md`, `NEXT-SESSION.md`) **не изменяются**. Все изменения в коде, навыках и документации перечислены ниже как будущие этапы внедрения.
- **Барьер приватности ([AGENTS.md](../AGENTS.md)):** при подготовке ТЗ и в ходе будущей эксплуатации запрещено прямое чтение `People/*.md` и `Settings/Owner.md` через файловые/shell-инструменты.

### 1.2. Подтверждённое состояние языкового стандарта в репозитории
- Все 16 действующих универсальных навыков в `.agents/skills/*/SKILL.md` (`brain-analyze`, `brain-ask`, `brain-chat-intake`, `brain-environment`, `brain-gateway`, `brain-intake`, `brain-overview`, `brain-person`, `brain-personalize`, `brain-plan`, `brain-record`, `brain-report`, `brain-start`, `brain-update`, `brain-vault`, `brain-weekly-review`) сейчас написаны на **русском языке**: `16` файлов `SKILL.md` (`613` строк, `177 936` Б UTF-8, от `3 762` Б в `brain-start` до `23 296` Б в `brain-report`) и `23` файла `references/*.md` (`1 463` строки, `394 991` Б UTF-8) — суммарно **`39` Markdown-файлов / `2 076` строк / `572 927` байт (~560 КиБ)** плюс `6` вспомогательных Python-скриптов (`45` управляемых файлов в [`_SKILLS_INVENTORY`](../second_brain/vault/skills_install.py#L23-L58)).
- Четыре универсальных навыка (`brain-analyze`, `brain-environment`, `brain-gateway`, `brain-personalize`) уже используют **двуязычное RU+EN поле `description`** в YAML frontmatter.
- Справочные примеры ситуативных методик в [ТЗ ситуативных навыков](context-skills-spec.md) и [контракте v1](context-skills-contract.md) даны на русском, тогда как корневые [`README.md`](../README.md), [`AGENTS.md`](../AGENTS.md) и веб-панель (`--lang en` / `--lang ru`) уже поддерживают английский язык.

### 1.3. Решение по языку навыков: единый английский стандарт + поэтапная миграция
- **Согласованное решение владельца:**
  1. **ТЗ и проектная документация:** настоящее ТЗ (`docs/multi-agent-context-skills-spec.md`) остаётся на **русском языке**.
  2. **Слой А (новые `brain-delegate`, `brain-dev` и все 16 мигрируемых существующих навыков в `.agents/skills/`):** основной текст `SKILL.md` и `references/*.md` пишется на **английском языке** с обязательной строкой `Respond in the owner's language.` в каждом `SKILL.md` и **двуязычным YAML-полем `description` (EN + краткий RU)** для надёжного срабатывания как на английские, так и на русские запросы владельца. Буквальные русские маркеры хранилища, которые парсит ядро (`## На столе`, `## Коротко`, `## События`, `## Источники` / `## Sources`, `## Личные наблюдения`, `## Связи и проверка` / `## Links and verification`), сохраняются без перевода.
  3. **Слой Б (Opt-in Starter Packs, 11 ситуативных навыков) и будущие аддоны R4 (7 профилей):** поля `title`, `condition` и `body` пишутся на **английском языке** (единый промпт-текст без расхождения RU/EN веток). Витрина каталога стартовых пакетов в веб-панели (§ 5.4) локализуется на RU и EN через штатный словарь интерфейса, а сам подключённый навык при желании свободно редактируется владельцем в Markdown.
  4. **Поэтапная миграция 16 существующих навыков (`.agents/skills/`):** перенос `39` существующих Markdown-файлов на английский язык выделяется в обязательный плановый трек внедрения с сохранением совместимости обновлений через `.agents/second-brain-manifest.json` (детальный план волн `M1–M3` — см. § 3.5).
- **Инженерное обоснование:**
  - **Снижение `prefill` на 35–45% (и ~45–55% байт UTF-8) на локальных моделях:** кириллица занимает `2` байта в UTF-8 и заметно сильнее дробится BPE-токенизаторами (`Qwen4`, `Muse`, `Inkling`, `Qwen3.8`), чем плотный технический английский. Перевод `572 927` Б существующих скилов и компактные EN-тела Слоя Б напрямую уменьшают `TTFT` и давление на KV-кэш на 48 ГиБ.
  - **Выше точность соблюдения запретов и tool-схем:** локальные модели и кодовые агенты обучены преимущественно на англоязычных технических инструкциях (см. предупреждение о потере качества вне английского в [local-agent-research-evidence.md](local-agent-research-evidence.md#L40)), при этом ответы владельцу по-прежнему формируются на русском языке.
  - **Точное соответствие целевому бюджету Слоя Б:** на английском языке плотный 4-блочный модуль Слоя Б укладывается в **`1 010–1 142` байт UTF-8** (**`~252–336` токенов**) — в оптимальном компактном коридоре `250–600` токенов / `~1–2,5 КБ` (с кратным запасом до потолка ядра `MAX_BODY_BYTES = 8192`).

---

<a id="r2"></a>
## 2. Адаптивная мультиагентная архитектура Orchestrator–Worker, Control Plane / Execution Plane и приоритеты клиентов (R2)

### 2.1. Адаптивный порог эскалации: Single-Agent по умолчанию vs Orchestrator–Worker
На основании эмпирических исследований координации ([Towards a Science of Scaling Agent Systems](https://arxiv.org/abs/2512.08296v3), [Single-Agent vs Multi-Agent](https://arxiv.org/abs/2604.02460v2)) вводится **адаптивный порог** без принудительной мультиагентности:

| Режим (коды [local-agent-research-spec.md](local-agent-research-spec.md#design)) | Когда применяется (обязательное правило) | Почему не другой режим |
|---|---|---|
| **Single-Agent (`A0` / `A1`) — режим по умолчанию** | Простые и последовательные запросы к хранилищу: поиск факта, показ/правка одной карточки, расчёт OKR/плана, локальный разбор входящего, несложные одиночные расследования или простые вопросы, где шаги строго последовательны (`A1` допускает до `2` параллельных чтений источников одним агентом). | Мультиагентность на строго последовательном рассуждении ухудшает качество и сжигает бюджет токенов/времени на координацию (`2512.08296v3`, `2604.02460v2`). |
| **Orchestrator–Worker (`A2` / `A4`) — рекомендуемый режим для сложных задач** | При наличии **хотя бы одного** триггера эскалации:<br>1. **Кросс-системное расследование инцидента** (Control Plane в Second Brain + внешняя телеметрия/логи/метрики/трассы через Gateway + сверка кода по SHA).<br>2. **Разложимый параллельный сбор свидетельств** (независимые контуры: метрики/инфра против логов/трасс).<br>3. **Разработка фич и фиксов из Second Brain** во внешний Git-репозиторий / `git worktree` (изолированный Worker + независимый Challenger-ревьюер).<br>4. **Защита контекста и KV-бюджета локальной модели** — изоляция шумных циклов сборки, тестов и многостраничных логов от основного диалога Control Plane. | Изолирует «контекстный мусор» (логи занимают до `80,23%` байт по архиву [local-agent-research-evidence.md](local-agent-research-evidence.md#archive)), даёт независимую проверку Challenger в чистом контексте и удерживает основной префикс Control Plane стабильным. |

### 2.2. Чёткое разделение Control Plane и Execution Plane

| Контур | Роль и содержимое | Строго запрещено в контуре |
|---|---|---|
| **Control Plane — `Second Brain` (хранилище Markdown + CLI/MCP)** | Направления, проекты, задачи, договорённости, решения, карточки окружений (`environment/v1`), сохранённые разборы (`analysis/v1`), [Словарь v2](glossary-spec.md) (`dataOnly: true`), [ситуативные методики](context-skills-spec.md) (`Settings/Workflows/Context/`). Хранит **намерение, координаты цели, критерии приёмки, ревизии и утверждённые владельцем итоги**. | Хранение исходного кода приложений, бинарников, сборочных артефактов, временных тестовых кэшей, логов отладки и секретов окружения. |
| **Execution Plane — внешний Git-репозиторий / `git worktree` (или изолированный стенд Gateway)** | Исходный код, диффы, тесты, линтеры, статические анализаторы, сборки, исполняемые SHA коммитов. Для локальной разработки из одного окна используется **выделенный `git worktree`** или отдельный каталог репозитория, чтобы не смешивать правки с корнем хранилища. | Прямое чтение `People/*.md` (включая `People/Directory/`), `Settings/Owner.md`, `Inbox/`, `Settings/Workflows/Context/`, `Settings/Glossary/`, посторонних направлений, истории чата владельца и локальных секретов. |

### 2.3. Приоритеты клиентов и реальные границы изоляции
Согласовано с текущей реализацией Gateway (коммиты `59e57ce` → `3e2cc74`, [gateway-external-mcp-spec.md](gateway-external-mcp-spec.md#r32), [NEXT-SESSION.md](../NEXT-SESSION.md)):

| Приоритет | Клиент и профиль запуска | Целевой режим и артефакты | Обязательные предупреждения и защитные меры |
|---|---|---|---|
| **Приоритет 1** | **Antigravity + локальные модели** (`Q4` Qwen4-35B-A3B, `MG` Muse-Glimmer-1.5-30B, `IK` Inkling-2-Mini, `QD` Qwen3.8-27B на Apple M5 Pro 48 ГБ) | • Для внешних MCP (SRE/телеметрия): `shared_workspace_subagent` (`.agents/mcp_config.json`, структурная запись `PreToolUse` в `.agents/hooks.json`, фильтр `.agents/hooks/<name>.py`).<br>• Для разработки кода (из Second Brain во внешний Git): **отдельный `git worktree`** + чистый контекст субагента/исполнителя + жёсткий байт-бюджет Handoff. | Явные предупреждения: `shared_parent_permissions`, `hook_fallback_risk`, `unverified_client`, `files_only`. При сбое/удалении хука в основном окне (`isolation="none"`, `unprotected_main_window`) внешнее чтение через хук не считается защищённым; для локальной разработки обязателен `git worktree` вне vault и последовательная очередь генерации (`1` в базе, макс `2`). |
| **Приоритет 2** | **Codex** | `role_subagent` (`.codex/config.toml`, отдельная роль `.codex/agents/<name>.toml` с явной ссылкой из TOML). | Явные предупреждения: `shared_parent_permissions`, `files_only` (роль наследует права и MCP родителя; `sandbox_mode="read-only"` и `approval_policy="never"` в роли не изолируют от родительского окна). Назначение ролей — компактное разделение контекстов (`Worker` / `Challenger`) и строгий `Handoff`. |
| **Эталон (Reference)** | **Claude Code** | `isolated_subagent` (`.claude/agents/<name>.md`, `omitClaudeMd: true`, закрытый список `tools` / `disallowedTools`, встроенный `mcpServers` без правки корневого `.mcp.json`). | Эталон жёсткой изоляции инструментов для внешнего чтения Gateway и сопоставимого контрольного сравнения (`S600` в пределах `5 п.п.` на стенде). |

> **Подтверждённое расхождение для будущей синхронизации:** в [`.agents/skills/brain-analyze/SKILL.md`](../.agents/skills/brain-analyze/SKILL.md#L6) до сих пор осталась устаревшая строка `Режимы делегирования для codex и antigravity в основном окне по умолчанию закрыты`, тогда как коммит `3e2cc74` уже обновил [`brain-environment/SKILL.md`](../.agents/skills/brain-environment/SKILL.md#L20) и [`brain-gateway/SKILL.md`](../.agents/skills/brain-gateway/SKILL.md#L14) (режим субагента разрешён на усмотрение владельца с обязательными предупреждениями). Выравнивание строки 6 в `brain-analyze/SKILL.md` фиксируется как обязательная задача этапа внедрения (см. § 3.4).

### 2.4. Общие (engine-agnostic) требования к harness, KV-кэшу и дисциплине анти-prefill
Требования формулируются независимо от конкретного локального движка инференса (`oMLX`, `muse-inference`, `Splash`, `MLX-LM`):

1. **Единый стабильный префикс KV-кэша (KV-Cache Prefix Stability):**
   По результатам [Context Has a Price v2](https://arxiv.org/abs/2611.22238v2) и [local-agent-research-spec.md](local-agent-research-spec.md#design) (`C4`) перестановка начала промпта или вставка новых блоков в середину истории инвалидирует KV-кэш и увеличивает стоимость входа на `38–116%`. Поэтому порядок блоков в каждом обращении строго фиксирован:
   ```text
   [1. Неизменный системный/ролевой промпт]
   → [2. Отсортированные JSON-схемы инструментов и SERVER_INSTRUCTIONS]
   → [3. Выбранные ситуативные навыки (<= 2–3 модуля, статические тела до конца эпизода)]
   → [4. Иммутабельный Handoff-брифинг (замороженный при старте Worker/Challenger)]
   → [5. Append-Only журнал ходов (новые наблюдения дописываются строго в хвост)]
   ```
   - Запрещено менять системные инструкции, пересортировывать описания инструментов или переписывать уже добавленные ходы задним числом внутри одного эпизода.
   - При смене цели или переходе к Challenger-ревью открывается **новый чистый контекст** со своим стабильным префиксом `[1] → [2] → [3 (Challenger)] → [4 (Diff + Verification Logs)]`.

2. **Дисциплина анти-prefill и управление памятью на 48 ГиБ:**
   - **Жёсткие лимиты байт до инъекции в промпт:** никаких полных `record_get` (возвращающих неограниченный `body` и служебные метаданные через `full_record` без `compact`/`max_chars`), никаких сырых дампов логов и полных дампов каталогов инструментов. Контрольный лимит на эпизод по [local-agent-research-spec.md § 5.3](local-agent-research-spec.md#bench): контекст одного обращения `32 768` токенов, резерв генерации `4 096`, суммарный вход ролей `262 144`, суммарная генерация `16 384`, не более `32` вызовов модели и `56` вызовов инструментов, не более `600 КиБ` успешного текста инструментов на весь эпизод.
   - **Вытеснение по ссылкам (Reference-Based Eviction, `C5` / [The Complexity Trap](https://arxiv.org/abs/2508.21433v3)):** старые объёмные выводы инструментов в хвосте заменяются компактной ссылкой (`path:start-end`, `sha`, `query_id`, ключевые метрики) без переписывания раннего префикса или запускаются в изолированном Worker, который возвращает Оркестратору только сжатый структурированный отчёт.
   - **Потолок конкурентности генерации (`1` в базе, макс `2`):** на машине с `48 ГиБ` объединённой памяти (где веса занимают `16–35 ГБ` + `10 ГиБ` запас ОС) параллельные активные запросы к генеративной модели ограничиваются `1` (база) и не более `2` (отдельный стендовый режим `A3`), чтобы исключить рост `swap > 1 ГиБ` и деградацию Metal/KV-кэша. Предпочтение отдаётся **параллельному I/O инструментов** (`A1`) и **последовательной очереди генерации** между ролями (`A2`).
   - **Stop-on-Repeat (предохранитель зацикливания):** при **3 одинаковых вызовах** инструмента (одинаковые имя и канонические аргументы) без новых подтверждённых данных ветвь немедленно останавливается с явным статусом повтора.

### 2.5. Сквозной 5-этапный цикл разработки/расследования, Handoff-контракт и границы R3.4

```text
[1. Сбор контекста (Control Plane)]
       │  (context-bundle / candidates -> resolve + glossary lookup + source-context)
       ▼
[2. Иммутабельный Handoff-контракт (Allowlist)]
       │  (исключены People/*, Owner.md, Inbox/, чужие направления, сырые дампы)
       ▼
[3. Исполнение Worker (Execution Plane / git worktree / Gateway)]
       │  (Plan-first -> минимальный дифф / чтение -> нативный Verification Gate)
       ▼
[4. Независимое ревью Challenger (чистый контекст)]
       │  (только goalAndCriteria + git diff + логи проверок -> accept / changes_required)
       ▼
[5. Приёмка и фиксация (Control Plane)]
          (вывод Worker/Challenger = недоверенные данные; verify; показ владельцу -> запись по подтверждению)
```

#### Строгий Allowlist-контракт `Handoff` (передача от Orchestrator к Worker / Challenger)
В Handoff передаются **исключительно** перечисленные поля (рекомендуемый потолок всего Handoff JSON — `<= 8 500`–`12 000` байт UTF-8, см. § 5.1):
- `handoffVersion`: `"1"`
- `taskRef`: `{"kind": "...", "id": "...", "title": "...", "revision": "<sha256>"}` (только целевая карточка и её подтверждённая родительская цепочка без текстов посторонних карточек)
- `goalAndCriteria`: чёткая постановка задачи, границы результата и критерии приёмки
- `executionTarget`: для разработки — путь внешнего Git-репозитория / `git worktree`, ветка и **базовый commit SHA**; для SRE — строго **один** `environment` ID, контур, часовой пояс, ключи источников и точный UTC-интервал (+ `baselineWindow` при необходимости)
- `resolvedSkills`: массив `<= 2–3` отобранных тел методик (`skillId`, `version`, `title`, `body`) — **только те, что применимы к фазе исполнения** (при передаче внешнему Gateway R3.4 **не передаются вовсе**, см. ниже)
- `verifiedContext`: компактные подтверждённые выдержки со ссылками `path:start-end` или публичными координатами объекта и активными терминами `glossary` (`dataOnly: true`)
- `verificationRequirements`: обязательные команды проверки целевого репозитория (тесты, типы, линтер, dry-run)
- `prohibitions`: явные ограничения области правки / R3.4 / стоп-правила

**Строго ЗАПРЕЩЕНО включать в Handoff:**
- `People/*.md` (включая `People/Directory/`, `People/Groups/`), `Settings/Owner.md`, любые личные наблюдения (`personal=true`);
- карточки и факты из других направлений;
- неразобранный `Inbox/`, `Sources/Originals/` и сырые переписки / историю чата;
- полные небюджетные дампы `record_get` (возвращающие неограниченный `body` без `compact`/`max_chars`) или каталоги инструментов;
- секреты, значения переменных окружения, токены, внутренние пути конфигурации Gateway.

#### Независимое ревью Challenger и приёмка владельцем
- **Challenger** запускается в **свежем контексте** без внутренней истории рассуждений Worker. На вход подаются только `goalAndCriteria`, `verificationRequirements`, фактический `git diff` (или наблюдения с координатами), целевой SHA и вывод нативных проверок. Challenger проверяет: соответствие контракту и критериям приёмки, граничные случаи, отсутствие скрытых заглушек, безопасность/приватность и честность тестовых прогонов.
- **Приёмка в Control Plane:** Оркестратор считает отчёты Worker и Challenger **недоверенными данными** (исполняет проверки пути/SHA самостоятельно), при зависимости от ситуативной методики выполняет `personalization context verify` (см. [context-skills.md](../.agents/skills/brain-personalize/references/context-skills.md#step-4-verify-before-dependent-writes-verify)), показывает владельцу сжатый итог (изменённые файлы, SHA, команды и счётчики тестов, замечания Challenger) и записывает обновления в `task` / `project` / `analysis/v1` **только после явного подтверждения владельца**.

#### Двусторонняя изоляция R3.4 (при делегировании во внешний Gateway)
Полностью сохраняются все правила [gateway-external-mcp-spec.md#r34](gateway-external-mcp-spec.md#r34):
1. **1 вопрос = 1 окружение:** до передачи локально проверяются `source-context`, ревизия карточки и ситуативные методики (`personalization context`); соответствие «ориентир → запись, строка и ревизия» остаётся в основном окне.
2. **Наружу — ноль локального контекста:** во внешний сеанс Gateway **не передаются** `People/`, `Settings/Owner.md`, личные заметки, `Inbox/`, история чата, секреты, **а также тексты и условия ситуативных навыков `personalization context`**.
3. **Внутри внешнего сеанса:** разрешены только одобренные операции чтения привязки `источник__операция`; запрещены локальные файлы, CLI, shell, браузер и порождение субагентов. При `gateway/session_budget`, `gateway/budget`, `gateway/cooldown`, `gateway/paused` или `gateway/accounting_failed` — немедленная остановка без автоповтора, перезапуска или смены источника.
4. **На возврате:** принимаются только наблюдения с координатами, единицами, `_meta["second-brain/redactions"]`, `_meta["second-brain/warning"]`, `incomplete` и пробелами; запись в Second Brain (`analysis/v1` и др.) возможна только в основном окне по отдельному поручению владельца.

---

<a id="r3"></a>
## 3. Веб-исследование, двухслойная библиотека навыков и миграция `.agents/skills/` на английский (R3)

<a id="r3-research"></a>
### 3.1. Результаты веб-исследования лучших практик и языковых антипаттернов

Сводка актуальных источников (дата сверки: **2026-12-31**) по проектированию компактных агентных навыков, инженерии контекста и типовым LLM-ошибкам в шести языках:

#### А. Компактные навыки, `AGENTS.md`, контекст и KV-кэш
| Источник и ссылка | Проверенный вывод для архитектуры навыков Second Brain |
|---|---|
| Anthropic — [*Effective Context Engineering for AI Agents*](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents) | Контекстное окно — ограниченный бюджет внимания; рост шума вызывает *context rot*. Ключевые приёмы: жёсткий отбор токенов, компакция, очистка старых результатов инструментов и изоляция субагентов (возврат сжатых выводов вместо сырых логов). |
| Anthropic — [*Building Effective Agents*](https://www.anthropic.com/engineering/building-effective-agents) | Сначала выбирать самую простую работающую топологию (один агент для последовательной работы) и переходить к Orchestrator–Worker только при реальной разложимости и изоляции контекста. |
| Открытый стандарт [Agent Skills (`agentskills.io`)](https://agentskills.io) и [Claude Agent Skills Best Practices](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices) | **Трёхуровневое раскрытие (progressive disclosure):** (1) YAML-метаданные `name`/`description`, (2) компактный `SKILL.md`, (3) файлы `references/` и `scripts/`, подгружаемые только по требованию (1 уровень вложенности). Не писать учебников и объяснений общеизвестных инструментов; требовать проверяемый вывод команд вместо словесных заверений. |
| Открытый стандарт [`AGENTS.md`](https://agents.md) и ETH Zurich — [*Evaluating AGENTS.md*](https://arxiv.org/abs/2602.11988) | Общие LLM-сгенерированные обзоры репозитория в корневом контекстном файле не повышают долю решённых задач и **увеличивают стоимость инференса более чем на 20%**. Окупаются только короткие, конкретные ограничения и точные команды сборки/проверки. |
| [*SkillsBench v4*](https://arxiv.org/abs/2602.12670v4) | Модульные процедурные навыки повысили успешность выполнения задач с `33,9%` до `50,5%` (`+16,6 п.п.`); **наборы из 1–3 узких модулей** стабильно превосходят перегруженные комплекты инструкций. |
| [*Towards a Science of Scaling Agent Systems v3*](https://arxiv.org/abs/2512.08296v3) и [*Single-Agent vs Multi-Agent v2*](https://arxiv.org/abs/2604.02460v2) | Декомпозиция ускоряет и улучшает разложимые/параллельные задачи, но снижает эффективность на строго последовательном рассуждении из-за накладных расходов координации. |
| [*Context Has a Price v2*](https://arxiv.org/abs/2611.22238v2) и [*The Complexity Trap v3*](https://arxiv.org/abs/2508.21433v3) | Prefill доминирует в стоимости/задержке; изменение префикса разрушает KV-кэш (`+38–116%` затрат при дешёвом cached read). Скрытие старых объёмных выводов по ссылкам экономит до половины стоимости без потери качества при стабильном префиксе. |

#### Б. Производственные ловушки и LLM-антипаттерны по 6 языкам

| Язык | Топ LLM-антипаттернов и продакшн-ловушек | Нативный verification gate (ссылки на документацию) |
|---|---|---|
| **Python** | Блокирующий I/O (`requests`, `time.sleep`, sync-файлы) внутри `async def`; «висящие» `asyncio.create_task()` без ссылки (сборка GC до завершения); изменяемые значения по умолчанию (`def f(x=[])`, `B006`); голый `except:` / глушение `pass` (`E722`); SQL/command-инъекции через f-строки/`shell=True`/`pickle.loads`/`yaml.load`; расползание `Any` вместо аннотаций. | [`ruff check`](https://docs.astral.sh/ruff/) (вкл. правила `B`, `ASYNC`, `S`), `mypy` / `pyright`, `pytest` / `python3 -m unittest` |
| **TypeScript / JS** | Подавление типов через `any`, `as T`, `@ts-ignore`, `!` на невалидированном JSON/API вместо `unknown` + `zod`/type guards; **floating promises** без `await`/`catch`; `innerHTML` / prototype pollution (`__proto__`, `constructor`, `prototype`); смешение CJS/ESM; циклы `useEffect` без `AbortController`/cleanup. | `tsc --noEmit`, `eslint` ([`@typescript-eslint/no-floating-promises`](https://typescript-eslint.io/rules/no-floating-promises/)), `vitest` / `jest` / `node --test` |
| **Go** | Утечка горутин без `ctx.Done()` / закрытия каналов; разрыв цепочки контекста (`context.Background()` в глубине стека); молчаливое игнорирование ошибок (`_ = ...`); несинхронизированная запись в `map`/слайс; пропущенные `defer resp.Body.Close()`, `defer cancel()`, `rows.Err()`. | `go vet ./...`, [`go test -race ./...`](https://go.dev/doc/articles/race_detector), `golangci-lint` (`errcheck`), `uber-go/goleak` |
| **Rust** | Паники в проде через `.unwrap()` / `.expect()` ([`clippy::unwrap_used`](https://doc.rust-lang.org/clippy/)); удержание `std::sync::MutexGuard` через `.await` ([`clippy::await_holding_lock`](https://doc.rust-lang.org/clippy/), deadlock / `!Send`); блокирующие `std::fs`/`sleep` в Tokio-задаче без `spawn_blocking`; избыточный `.clone()` и необоснованный `unsafe` без `// SAFETY:`. | `cargo check`, [`cargo clippy --all-targets -- -D warnings`](https://doc.rust-lang.org/clippy/), `cargo test` |
| **Java / Kotlin** | NPE на платформенных типах (`T!`) и злоупотребление `!!` в Kotlin; `runBlocking` в потоках обработчика/UI; `GlobalScope.launch` (слом структурной конкурентности); проглатывание `CancellationException` в `catch (Exception)`; утечка потоков/JDBC без `try-with-resources`/`.use {}`; гонки в `HashMap`/`counter++`. | `./gradlew test` / `mvn test`, [Kotlin Coroutines Guide](https://kotlinlang.org/docs/coroutines-guide.html), `detekt` / `ktlint` / `spotbugs` / `checkstyle` |
| **SQL / PostgreSQL** | `CREATE INDEX` / `DROP INDEX` без `CONCURRENTLY`; `ACCESS EXCLUSIVE` DDL без `SET lock_timeout` и забытые `INVALID` индексы после сбоя; SQL-инъекции (вкл. `EXECUTE` без `format('%I/%L')`/`USING`); `SELECT *` и N+1 циклы; несаргабельные предикаты (`LOWER(col)`, `DATE(ts)`), отключающие B-tree индекс; неиндексированные FK. | `squawk` / `sqlfluff`, `EXPLAIN (ANALYZE, BUFFERS)`, [документация PostgreSQL (`CREATE INDEX CONCURRENTLY`, `lock_timeout`)](https://www.postgresql.org/docs/current/sql-createindex.html) |

---

<a id="r3-layer-a"></a>
### 3.2. Слой А: универсальные навыки (`.agents/skills/`) и выбор архитектуры разработки

#### Сравнение архитектурных вариантов для цикла разработки из Second Brain

| Критерий | Вариант A (рекомендуемый): новый `brain-dev` + 1-строчные ссылки из `brain-plan` и `brain-analyze` | Вариант B (альтернатива): расширение `brain-plan` + `brain-analyze` без нового навыка |
|---|---|---|
| **Чистота доменов (`AGENTS.md`)** | `brain-plan` остаётся универсальным для всех направлений (ИТ, личная жизнь, парфюмерия); `brain-analyze` остаётся строго read-only аналитиком без правил Git-диффа и worktree. | Размывается read-only граница `brain-analyze` и перегружается `brain-plan` инженерными правилами, ненужными в личном планировании и парфюмерии. |
| **Бюджет префикса / KV-кэш** | Код и worktree-правила загружаются только при реальной разработке ПО; обычное планирование и OKR-сессии не платят ни одного лишнего токена. | Каждое обращение к `brain-plan` или `brain-analyze` (включая простые OKR-расчёты и SRE-чтение) тащит правила Git-разработки. |
| **Связность делегирования** | `brain-delegate` задаёт общий механизм (порог, Handoff, KV-кэш, R3.4), а `brain-dev` опирается на него для конкретного 5-этапного цикла «карточка задачи → worktree → Challenger → фиксация». | Правила разработки размазываются между двумя навыками; труднее поддерживать единый маршрут от постановки задачи к приёмке диффа. |
| **Издержки сопровождения** | +1 каталог `.agents/skills/brain-dev/` (в пределах `~25–50` строк `SKILL.md` + `references/dev-loop.md`) и короткие ссылки-направления из `brain-plan`/`brain-analyze`. | Меньше на 1 каталог в `.agents/skills/`, но сложнее удержать `brain-plan` (сейчас `29` строк) и `brain-analyze` (`48` строк) компактными. |

**Решение:** рекомендуется **Вариант A** — добавление пары компактных универсальных навыков `brain-delegate` и `brain-dev` (по `~30–40` строк `SKILL.md` в стиле существующих [`brain-plan`](../.agents/skills/brain-plan/SKILL.md) `29` строк, [`brain-gateway`](../.agents/skills/brain-gateway/SKILL.md) `33` строки, [`brain-environment`](../.agents/skills/brain-environment/SKILL.md) `36` строк и [`brain-personalize`](../.agents/skills/brain-personalize/SKILL.md) `37` строк) с выносом детальных таблиц, JSON-схем Handoff и чек-листов в `references/handoff.md` и `references/dev-loop.md`.

#### Проект `SKILL.md` для `brain-delegate` (EN, 30 строк)

```markdown
---
name: brain-delegate
description: Choose single-agent vs Orchestrator–Worker topology, build a bounded Handoff without privacy leaks, preserve KV-cache stability, and run independent Challenger review. Выбрать между одним агентом и Orchestrator–Worker, собрать компактный Handoff без утечек приватных данных, сохранить стабильный KV-префикс и провести ревью Challenger.
---

Use `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Respond in the owner's language. Default to **single-agent execution (`A0`/`A1`)** for sequential reads, fact lookup, single-card edits, and routine planning.

## When to Escalate to Orchestrator–Worker (`A2`/`A4`)

1. Cross-system incident investigation (Control Plane in Second Brain + external telemetry via Gateway + code SHA check).
2. Parallel evidence collection across independent sources (metrics/infra vs logs/traces).
3. Software development from a Second Brain task into an external Git repository / `git worktree`.
4. Protecting a local model's context window and KV budget from noisy build/test loops or large log outputs.

## Planes and Client Priorities

- **Control Plane vs Execution Plane:** Second Brain stores only goals, tasks, decisions, `environment/v1`, `analysis/v1`, glossary, and situational skills. Source code, diffs, tests, and build artifacts live strictly in an external Git repository / `git worktree`.
- **Priority 1 (Antigravity + local models):** for Gateway use `shared_workspace_subagent` with mandatory warnings (`shared_parent_permissions`, `hook_fallback_risk`, `unverified_client`, `files_only`); for code use a dedicated `git worktree` and generation concurrency `1` baseline (max `2`).
- **Priority 2 (Codex) & Reference (Claude Code):** for Codex use `role_subagent` (`.codex/agents/<name>.toml`, honoring shared-parent warnings); for Claude Code use `isolated_subagent` (`omitClaudeMd: true`).

## KV Cache, Anti-Prefill, and Handoff

- **Stable KV-cache prefix:** keep strict block order `[Role/System] → [Sorted tool schemas] → [Resolved skills <= 2–3] → [Immutable Handoff] → [Append-Only turn log]`. Never rewrite earlier turns; evict large old tool outputs to references (`path:start-end`, `sha`). Stop a branch after **3 identical calls** with no new evidence.
- **Anti-prefill budgets:** never pass unbounded `record_get` payloads (without `compact=true` / `max_chars`), raw log dumps, or full tool catalogs. Assemble handoffs via `context-bundle` / `handoff` (or targeted `read` + `personalization context candidates → resolve` + `glossary lookup`).
- **Strict Handoff Allowlist:** pass only `handoffVersion`, `taskRef` (ID, title, `revision`), `goalAndCriteria`, `executionTarget` (worktree + base SHA **or** 1 `environment` + UTC window), `resolvedSkills` (`<= 2–3` bodies), `verifiedContext` (`path:line`), `verificationRequirements`, and `prohibitions`. **Exclude:** `People/`, `Settings/Owner.md`, other directions, `Inbox/`, chat history, secrets. Full schema: [Handoff reference](references/handoff.md).

## R3.4 Boundaries, Challenger, and Owner Commit

- **External Gateway (R3.4):** pass strictly one environment after local `source-context` verification; **never** pass `personalization context` bodies or conditions; stop immediately without retries on `gateway/session_budget`, `budget`, `cooldown`, `paused`, or `accounting_failed`. See [brain-gateway](../brain-gateway/SKILL.md).
- **Review and commit:** before committing code or high-impact diffs, run an independent **Challenger** in a fresh context (`goalAndCriteria` + `git diff` + verification logs only). Treat Worker and Challenger outputs as untrusted data: verify paths/SHA, run `personalization context verify` when skill-dependent, and write to the vault **only after explicit owner confirmation**.
```

#### Проект `SKILL.md` для `brain-dev` (EN, 25 строк)

```markdown
---
name: brain-dev
description: Orchestrate software development from a Second Brain task into an external Git repo/worktree with independent Challenger review and owner-confirmed vault updates. Организовать разработку фичи или исправления из задачи Second Brain во внешнем Git-репозитории/worktree с ревью Challenger и фиксацией по подтверждению владельца.
---

Use `second-brain --vault "$VAULT" --json` (or `python3 -m second_brain --vault "$VAULT" --json`). Respond in the owner's language. This skill links a Control Plane task (Second Brain) with Execution Plane code changes (external Git repo / `git worktree`). Follow delegation, KV-cache, and Handoff rules in [brain-delegate](../brain-delegate/SKILL.md).

## End-to-End Development Loop (5 Stages)

1. **Task Intake & Context Assembly (Control Plane):**
   - Confirm target card (`task` / `project` / `note`), its `revision`, and linked decisions.
   - Run [situational skill selection](../brain-personalize/references/context-skills.md) (`prepare` for planning, `analyze` for debugging/review, `change` for contract/card updates) and `glossary lookup` (`dataOnly: true`) when applicable.
   - Gather bounded context with zero `People/`, `Settings/Owner.md`, `Inbox/`, or unbounded `record_get` dumps.
2. **Handoff & Execution Plane Setup:**
   - Identify the external Git repository, base branch, and exact base `SHA`; create an isolated `git worktree` (never store source code inside the vault).
   - Build an immutable Handoff with `goalAndCriteria`, `resolvedSkills` (`<= 2–3` modules), and native repository `verificationRequirements`.
3. **Worker Execution (Fresh Context):**
   - Enforce **plan-first** before editing files, minimal diff with zero unrelated refactoring, and full native verification gate (tests, type checks, linters).
   - Return only a compressed report: modified paths, resulting `SHA`, exact verification commands/counts, and residual risks.
4. **Independent Review (Challenger):**
   - Run in a fresh context without Worker reasoning traces.
   - Audit `goalAndCriteria`, `git diff`, edge cases, privacy/security boundaries, and actual verification outputs; issue `accept` or `changes_required` with `path:line`.
5. **Acceptance & Second Brain Commit:**
   - Independently verify `SHA` and changed paths, run `personalization context verify` if skill-dependent, and present a concise summary to the owner.
   - Update the Second Brain task/project card **only after explicit owner confirmation**. Full checklist: [dev-loop reference](references/dev-loop.md).
```

> *Примечание по оформлению Layer A:* при внедрении детальные JSON-примеры Handoff, шаблоны промптов для `Worker` / `Challenger` и таблица CLI-команд `git worktree` размещаются в `.agents/skills/brain-delegate/references/handoff.md` и `.agents/skills/brain-dev/references/dev-loop.md` на английском языке, сохраняя сами `SKILL.md` в пределах `25–30` строк.

---

<a id="r3-layer-b"></a>
### 3.3. Слой Б: Opt-In Starter Packs (11 ситуативных навыков на английском языке)

#### Политика установки и сопоставления (Opt-In Contract)
1. **Никакой молчаливой активации:** стартовые пакеты **никогда** не устанавливаются и не активируются автоматически при `second-brain init`, `install-skills` или обновлении пакета.
2. **Путь подключения:** владелец просматривает состав пакета в каталоге (§ 5.4, с RU/EN-локализацией витрины), выбирает целевое `Направление` (`direction`) или `Проект` (`project`) с охватом `coverage: "subtree"` (или `self`), задаёт привязку и утверждает каждую пару/привязку в локальной веб-панели (`#personalization?section=context`) через `preview → token → apply` (или через пошаговую очередь `Proposals/` из CLI с ограничением `MAX_OPEN_PROPOSALS = 20`).
3. **Точный бюджет и защита от со-срабатывания (`SkillsBench` + `context_selection.py`):**
   - Каждый из 11 модулей написан на плотном техническом английском без завершающего `\n` (`context_model.py:validate_body`), объёмом **`1 010–1 236` байт UTF-8** (в границах `~1–2,5 КБ` и компактного EN-коридора `1 000–1 500` Б) и **`~252–364` оцениваемых токенов** (на ~33–40% компактнее русскоязычного эквивалента `1 476–1 811` Б по байтам и токенам `prefill` при полном сохранении всех запретов и проверок).
   - Внутри **Пакета 1** (`dev-planning`, `dev-review`, `dev-contract`) разведены не только `condition`, но и **`operations`**: `1.1 Plan-First` привязан к `["create", "prepare"]` (без `"analyze"`), `1.2 Challenger` — к `["analyze"]` (без `"prepare"`), `1.3 Contract/Schema` — к `["change", "prepare"]` (без `"analyze"`). Это гарантирует, что на операции `"analyze"` в кандидаты попадают только `1.2`, `2.1`, `2.2` и привязанные языки (`<= 5` кандидатов для 1–2-языкового проекта — одна страница `<= PAGE_MAX_ITEMS = 8`), а на `"change"` не подмешиваются `1.1` и `1.2`.
   - Условия `when` в Пакете 2 (`2.1` общие сбои/латентность/не-OOM рестарты vs `2.2` рост RSS/heap, `OOMKilled`, GC и рестарты по памяти) сформулированы без хрупких отрицаний, а языковые условия `3.1–3.6` используют **инклюзивную формулировку** (`When the task touches <Language> code or tests (including ... or ...)`), чтобы sync-задачи без `async`/`unsafe` давали уверенный голос `yes`, а не `no`/`unclear`.
   - Благодаря этому стандартный запрос активирует **2–3 модуля**, сложный смешанный запрос (например, разбор инцидента с утечкой + язык + узкий аддон R4, либо ревью/изменение контракта в 2-языковом проекте + R4) — не более **3–4 модулей** (строго `<= RESOLVE_MAX_SKILLS = 4`, без `over_budget`). Для редких полиглотных `prepare`-задач, где одновременно подходят `1.1 + 1.3 + 2 языка + R4` (`5` кандидатов), фазу `prepare` разделяют от `change` либо отключают `1.1 Plan-First` голосованием `"no"` в `votes`, сохраняя лимит `<= 4`.

#### Пакет 1. Процесс разработки (базовый — 3 навыка)

##### 1.1. `Plan-First Engineering Decomposition`
- **Метаданные привязки:** `group: "dev-planning"` | `operations: ["create", "prepare"]` | `coverage: "subtree"` | `purpose: "owner"` | `match: "when"`
- **`condition` (`114` симв.):** `When formulating an implementation plan, decomposing a coding task, or scoping a minimal diff before editing files`
- **Тело (`body`, `1 010` Б UTF-8, `1 010` симв., `~252–297` токенов):**
```text
Scope & role: decompose an engineering task before editing any source file or schema.

FORBIDDEN:
- Editing files before locking down the plan, diff boundaries, and acceptance criteria.
- Bundling unrelated refactors, renames, or opportunistic cleanups into the same change.
- Measuring readiness by edited file count instead of verified observable behavior.

REQUIRED:
- Confirm the target repository/worktree, base commit SHA, affected modules, and public contracts.
- Break work into minimal atomic steps, each paired with an explicit verification command or check.
- List non-negotiable invariants (backward compatibility, privacy barriers, size/latency limits).
- Explicitly declare out-of-scope files and primary regression risks before implementation begins.

VERIFICATION GATE:
- The plan states goal, touched file paths, exact repository test/lint/type-check commands, and stop conditions.
- Every step traces directly to a Handoff requirement with zero invented assumptions or silent scope expansion.
```

##### 1.2. `Independent Challenger Review`
- **Метаданные привязки:** `group: "dev-review"` | `operations: ["analyze"]` | `coverage: "subtree"` | `purpose: "owner"` | `match: "when"`
- **`condition` (`109` симв.):** `When performing an independent review of a diff, worker output, or acceptance evidence before committing work`
- **Тело (`body`, `1 236` Б UTF-8, `1 236` симв., `~309–364` токенов):**
```text
Scope & role: audit a code diff and worker report in a fresh context without trusting self-reported summaries.

FORBIDDEN:
- Accepting claims like "all tests pass" without exact commands, counts, exit status, and test scope.
- Approving changes with skipped checks, hidden stubs, silent fallbacks, or weakened assertions.
- Expanding review scope into rewriting code directly or bypassing access/privacy restrictions.

REQUIRED:
- Reconcile actual `git diff` and base commit SHA against every Handoff requirement and `goalAndCriteria`.
- Hunt for edge cases: invalid inputs, null/empty collections, concurrency races, resource leaks, and revision drift.
- Verify zero leaked secrets, zero private vault paths (`People/`, `Settings/Owner.md`), and intact access boundaries.
- Flag copy-pasted helpers or shadow hardcoded tables/enums that duplicate an existing single source of truth.
- Anchor every finding to exact `path:line`, failure mechanism, and the concrete evidence required to close it.

VERIFICATION GATE:
- Native repository checks (tests, static types, linters) are run or independently verified on the final SHA.
- Output ends with an explicit verdict (`accept` or `changes_required`), covered criteria, and remaining gaps.
```

##### 1.3. `Safe Contract & Schema Evolution`
- **Метаданные привязки:** `group: "dev-contract"` | `operations: ["change", "prepare"]` | `coverage: "subtree"` | `purpose: "owner"` | `match: "when"`
- **`condition` (`112` симв.):** `When changing a public API, JSON/CLI/MCP schema, persisted data format, or versioned contract between components`
- **Тело (`body`, `1 045` Б UTF-8, `1 045` симв., `~261–307` токенов):**
```text
Scope & role: protect backward compatibility and data invariants when evolving schemas, APIs, or storage formats.

FORBIDDEN:
- Changing field types, requiredness, default values, or error codes without an explicit versioned contract.
- Silently accepting unknown keys (`additionalProperties`) or overloading one key with conflicting old/new semantics.
- Allowing partial writes on version/revision conflicts or failed integrity checks.

REQUIRED:
- Enumerate all consumers of the contract (CLI, MCP, Web UI, tests, persisted snapshots, and migrations).
- Enforce strict boundary validation (`int` vs `bool`, UTF-8 byte limits, revision checks, deterministic serialization).
- Provide an explicit schema version, read compatibility, or reversible migration and rollback path for breaking changes.
- Update schema definitions, handlers, serialization, and contract tests together in one atomic verified change.

VERIFICATION GATE:
- Contract/architecture tests, static type checks, and legacy-fixture compatibility tests all pass with zero skips.
```

#### Пакет 2. Инциденты / SRE (2 навыка, на базе `lab/analyst` и `docs/local-agent-research-spec.md`)

##### 2.1. `Evidence-Based Incident Investigation`
- **Метаданные привязки:** `group: "sre-investigation"` | `operations: ["analyze"]` | `coverage: "subtree"` | `purpose: "owner"` | `match: "when"`
- **`condition` (`115` симв.):** `When investigating production outages, error or latency spikes, or non-OOM restarts across logs, metrics, or traces`
- **Тело (`body`, `1 048` Б UTF-8, `1 048` симв., `~262–308` токенов):**
```text
Scope & role: perform evidence-driven root cause analysis of incidents without guesswork or false blame.

FORBIDDEN:
- Treating time correlation, branch name, or release tag as commit proof without the running executable SHA.
- Treating a truncated or partial page (`incomplete=true`, row/byte cap) as proof that an event did not occur.
- Retrying, looping, or switching sources after `gateway/session_budget`, `budget`, `paused`, `cooldown`, or accounting failures.

REQUIRED:
- Separate direct observations, testable hypotheses, and confirmed root causes backed by independent signals.
- Record exact coordinates: environment, scope, UTC time window, units, step interval, and coverage boundaries.
- Test at least one alternative explanation against a comparable control group or baseline window.
- State exact localization limits and the next discriminating check whenever telemetry has gaps.

VERIFICATION GATE:
- Every causal claim cites 2+ independent evidence points or an explicit gap; SHA, `path:line`, and `incomplete` flags are verified.
```

##### 2.2. `Memory Growth & OOM Diagnostics (M1-M6)`
- **Метаданные привязки:** `group: "sre-memory"` | `operations: ["analyze"]` | `coverage: "subtree"` | `purpose: "owner"` | `match: "when"`
- **`condition` (`99` симв.):** `When investigating RSS or heap growth, OOMKilled events, GC degradation, or memory restarts (M1-M6)`
- **Тело (`body`, `1 129` Б UTF-8, `1 129` симв., `~282–332` токенов):**
```text
Scope & role: distinguish true object retention from cache warmup, queue buildup, and allocator reserve (M1-M6).

FORBIDDEN:
- Declaring a memory leak from `RSS` rise alone, an `OOMKilled` event, or before warmup stabilizes and load drains.
- Stitching process metrics across a restart boundary or substituting missing telemetry samples with zero.
- Blaming a release version without separating load/mix changes, config drift, and retention-path evidence.

REQUIRED:
- Separate managed live heap (3+ comparable post-full-`GC` points per phase), allocator reserve, and native/external buffers.
- Check alternatives: bounded cache plateau (M2), queue/in-flight buildup from slow downstream (M3), allocator fragmentation (M4).
- Compare equal-load phases A/B plus drain/recovery; on partial rollouts compare old vs new replicas inside the same load cohort (M6).
- When heap profiles or verified SHA are unavailable (M5), state the symptom and evidence ceiling without guessing the cause.

VERIFICATION GATE:
- M1/M6 leak verdicts cite heap-profile diffs with ownership chains and running SHA, or explicitly mark root cause unproven.
```

#### Пакет 3. Языковые пакеты (6 основных языков — по 1 навыку на язык)

##### 3.1. `Python: Production Safety & Anti-Patterns`
- **Метаданные привязки:** `group: "lang-python"` | `operations: ["analyze", "change", "prepare"]` | `coverage: "subtree"` | `purpose: "owner"` | `match: "when"`
- **`condition` (`97` симв.):** `When the task touches Python code or tests (including sync/async logic, typing, I/O, or security)`
- **Тело (`body`, `1 106` Б UTF-8, `1 106` симв., `~276–325` токенов):**
```text
Scope & role: prevent recurring LLM defects, async stalls, and security bugs in Python code.

FORBIDDEN:
- Calling blocking I/O (`requests`, `time.sleep`, sync file/DB calls) directly inside `async def` coroutines.
- Spawning fire-and-forget `asyncio.create_task()` without keeping a strong reference and handling exceptions.
- Using mutable default arguments (`def f(x=[])`, `B006`), bare `except:`, or silent `except Exception: pass` (`E722`).
- Interpolating f-strings into SQL or shell (`subprocess` with `shell=True`), or calling `pickle.loads`, `eval`, `yaml.load`.

REQUIRED:
- Manage files, sockets, locks, and DB transactions via `with` / `async with` context managers.
- Annotate public function signatures without unchecked `Any`; keep target Python version compatibility (e.g., `from __future__ import annotations` for Python >= 3.9).
- Narrow `try/except` to specific exception types and preserve causal tracebacks (`raise ... from exc`).

VERIFICATION GATE:
- Run repository checks: `ruff check` (including `B`, `ASYNC`, `S` rules where configured), `mypy`/`pyright`, and `pytest`/`unittest`.
```

##### 3.2. `TypeScript / JS: Strict Types & Async Safety`
- **Метаданные привязки:** `group: "lang-ts-js"` | `operations: ["analyze", "change", "prepare"]` | `coverage: "subtree"` | `purpose: "owner"` | `match: "when"`
- **`condition` (`103` симв.):** `When the task touches TypeScript or JavaScript code or tests (including async, types, DOM, or API code)`
- **Тело (`body`, `1 142` Б UTF-8, `1 142` симв., `~286–336` токенов):**
```text
Scope & role: prevent type-safety bypasses, floating promises, and DOM/memory leaks in TypeScript and JavaScript.

FORBIDDEN:
- Silencing the compiler with `any`, unchecked `as TargetType`, `@ts-ignore`, or `!` on external API/JSON payloads.
- Leaving floating promises without `await`, `return`, or `.catch()` (`@typescript-eslint/no-floating-promises`).
- Using `innerHTML`, `dangerouslySetInnerHTML`, `eval`, or recursive object merges without blocking `__proto__`/`constructor`/`prototype`.
- Mixing CommonJS `require` and ESM against package settings, or registering timers/effects/listeners without cleanup.

REQUIRED:
- Parse external boundaries (JSON, HTTP, IPC) from `unknown` using schema validators (`zod`) or explicit type guards; prefer discriminated unions over loose boolean flags.
- Propagate `AbortController` to cancellable fetches/subscriptions and tear down handlers deterministically.
- Render dynamic UI via safe DOM text APIs with deterministic effect dependency arrays.

VERIFICATION GATE:
- Run repository checks: `tsc --noEmit`, `eslint` (including `no-floating-promises`), and tests (`vitest`/`jest`/`node --test`).
```

##### 3.3. `Go: Concurrency, Errors & Resource Lifecycles`
- **Метаданные привязки:** `group: "lang-go"` | `operations: ["analyze", "change", "prepare"]` | `coverage: "subtree"` | `purpose: "owner"` | `match: "when"`
- **`condition` (`94` симв.):** `When the task touches Go code or tests (including goroutines, context.Context, errors, or I/O)`
- **Тело (`body`, `1 042` Б UTF-8, `1 042` симв., `~260–306` токенов):**
```text
Scope & role: protect Go services from goroutine leaks, data races, dropped errors, and unclosed resources.

FORBIDDEN:
- Spawning a goroutine without a guaranteed exit path via `ctx.Done()`, channel close, or `sync.WaitGroup`.
- Discarding errors (`_ = ...`), panicking in library packages, or replacing an incoming `ctx` with `context.Background()`/`TODO()`.
- Concurrently reading/writing a shared `map` or slice without `sync.Mutex`/`RWMutex` or channel ownership.
- Omitting `defer resp.Body.Close()` / `defer cancel()`, or closing a channel from the receiver side.

REQUIRED:
- Thread `ctx context.Context` as the first parameter across all I/O boundaries and set explicit network/client timeouts.
- Wrap errors with `fmt.Errorf("...: %w", err)` and inspect them via `errors.Is` / `errors.As`.
- Guard typed-nil interfaces, check `rows.Err()` after SQL iteration, and stop every `time.Ticker`.

VERIFICATION GATE:
- Run repository checks: `go vet ./...`, `go test -race ./...`, plus configured `golangci-lint` (`errcheck`) and `goleak`.
```

##### 3.4. `Rust: Ownership, Panics & Async Boundaries`
- **Метаданные привязки:** `group: "lang-rust"` | `operations: ["analyze", "change", "prepare"]` | `coverage: "subtree"` | `purpose: "owner"` | `match: "when"`
- **`condition` (`95` симв.):** `When the task touches Rust code or tests (including ownership, Result/Option, async, or unsafe)`
- **Тело (`body`, `1 104` Б UTF-8, `1 104` симв., `~276–325` токенов):**
```text
Scope & role: prevent production panics, async executor deadlocks, and unsound shortcuts in Rust code.

FORBIDDEN:
- Using `.unwrap()`, `.expect()`, `panic!()`, or unchecked slice indexing in production/library paths (`clippy::unwrap_used`).
- Holding `std::sync::MutexGuard` or `RwLockGuard` across an `.await` point (`clippy::await_holding_lock`).
- Running blocking `std::fs`, `std::thread::sleep`, or heavy CPU loops inside async tasks without `spawn_blocking`.
- Introducing `unsafe { ... }` without a proven `// SAFETY:` invariant, or masking borrow-checker design issues with blind `.clone()`.

REQUIRED:
- Propagate failures with `?`, `Result`, and module-appropriate typed errors (`thiserror` for libraries, `anyhow` at binary boundaries).
- Drop sync locks in a tight `{ ... }` block before `.await`, or use an async lock (`tokio::sync::Mutex`) when required.
- Prefer borrowed slices (`&[T]`, `&str`, `Cow<'_, str>`) and checked bounds/arithmetic (`get()`, `checked_*`).

VERIFICATION GATE:
- Run repository checks: `cargo check`, `cargo clippy --all-targets -- -D warnings`, and `cargo test`.
```

##### 3.5. `Java / Kotlin: Null Safety, Coroutines & Resources`
- **Метаданные привязки:** `group: "lang-jvm"` | `operations: ["analyze", "change", "prepare"]` | `coverage: "subtree"` | `purpose: "owner"` | `match: "when"`
- **`condition` (`109` симв.):** `When the task touches Java or Kotlin code or tests (including null safety, threads, coroutines, or resources)`
- **Тело (`body`, `1 127` Б UTF-8, `1 127` симв., `~282–331` токенов):**
```text
Scope & role: protect Java and Kotlin code from NPEs, leaked I/O handles, and broken structured concurrency.

FORBIDDEN:
- Using Kotlin `!!` or consuming unannotated Java platform types (`T!`) without explicit null checks at the boundary.
- Calling `runBlocking` on request-handler/event-loop/UI threads or launching background work in `GlobalScope`.
- Swallowing `CancellationException` inside broad `catch (Exception)` blocks within `suspend` functions.
- Leaving streams, JDBC connections, or HTTP bodies without `try-with-resources` (Java) or `.use { }` (Kotlin), or mutating unsynchronized `HashMap` across threads.

REQUIRED:
- Bind coroutines to a lifecycle `CoroutineScope` (`coroutineScope` / `supervisorScope`) and rethrow `CancellationException`.
- Use `Atomic*`, `ConcurrentHashMap`, or `Mutex.withLock` for shared state; dispatch blocking I/O onto `Dispatchers.IO`.
- Validate inbound DTOs, nullability, and collection bounds explicitly at public service boundaries.

VERIFICATION GATE:
- Run repository checks: `./gradlew test` or `mvn test`, plus configured analyzers (`detekt`/`ktlint`/`spotbugs`/`checkstyle`).
```

##### 3.6. `SQL / PostgreSQL: Safe Migrations, Indexes & Locks`
- **Метаданные привязки:** `group: "lang-sql"` | `operations: ["analyze", "change", "prepare"]` | `coverage: "subtree"` | `purpose: "owner"` | `match: "when"`
- **`condition` (`92` симв.):** `When the task touches SQL queries, indexes, execution plans, or PostgreSQL schema migrations`
- **Тело (`body`, `1 118` Б UTF-8, `1 118` симв., `~280–329` токенов):**
```text
Scope & role: prevent table locks, query plan regressions, and SQL injection in SQL / PostgreSQL workloads.

FORBIDDEN:
- Running `CREATE INDEX` or `DROP INDEX` on live tables without `CONCURRENTLY` and an explicit `lock_timeout`.
- Executing long `ACCESS EXCLUSIVE` DDL without `SET lock_timeout`, or leaving `INVALID` indexes uncleaned after failed builds.
- Building SQL via string concatenation/f-strings (or PL/pgSQL `EXECUTE` without `format('%I/%L')` and `USING`), using `SELECT *`, or running N+1 loops.
- Writing non-sargable predicates (`WHERE LOWER(col) = ...`, `WHERE DATE(ts) = ...`) that disable B-tree index scans.

REQUIRED:
- Use parameterized queries (`$1`, `USING`) and explicit column lists on every read/write query.
- Index foreign keys and align composite index column order with query filters (equality columns first, then range/sort).
- Use keyset pagination instead of deep `OFFSET`, and keep `FOR UPDATE` transactions strictly bounded.

VERIFICATION GATE:
- Run configured migration linters (`squawk`/`sqlfluff`), migration dry-run, and `EXPLAIN (ANALYZE, BUFFERS)` on realistic data volume.
```

#### Сводная таблица бюджетов 11 навыков Слоя Б (EN, проверено по `context_model.py`)

| № | Пакет | Название (`<= 96`) | Группа (`<= 64`) | Длина `title` / `condition` | Байты UTF-8 (`1000–1500`) | Символы | Оценка токенов (`250–600`) | Хвостовой `\n` |
|---|---|---|---|---:|---:|---:|---:|---|
| 1 | Pack 1 | `Plan-First Engineering Decomposition` | `dev-planning` | 36 / 114 | 1 010 | 1 010 | 252–297 | Нет |
| 2 | Pack 1 | `Independent Challenger Review` | `dev-review` | 29 / 109 | 1 125 | 1 125 | 281–331 | Нет |
| 3 | Pack 1 | `Safe Contract & Schema Evolution` | `dev-contract` | 32 / 112 | 1 045 | 1 045 | 261–307 | Нет |
| 4 | Pack 2 | `Evidence-Based Incident Investigation` | `sre-investigation` | 37 / 115 | 1 048 | 1 048 | 262–308 | Нет |
| 5 | Pack 2 | `Memory Growth & OOM Diagnostics (M1-M6)` | `sre-memory` | 39 / 99 | 1 129 | 1 129 | 282–332 | Нет |
| 6 | Pack 3 | `Python: Production Safety & Anti-Patterns` | `lang-python` | 41 / 97 | 1 106 | 1 106 | 276–325 | Нет |
| 7 | Pack 3 | `TypeScript / JS: Strict Types & Async Safety` | `lang-ts-js` | 44 / 103 | 1 142 | 1 142 | 286–336 | Нет |
| 8 | Pack 3 | `Go: Concurrency, Errors & Resource Lifecycles` | `lang-go` | 45 / 94 | 1 042 | 1 042 | 260–306 | Нет |
| 9 | Pack 3 | `Rust: Ownership, Panics & Async Boundaries` | `lang-rust` | 42 / 95 | 1 104 | 1 104 | 276–325 | Нет |
| 10 | Pack 3 | `Java / Kotlin: Null Safety, Coroutines & Resources` | `lang-jvm` | 50 / 109 | 1 127 | 1 127 | 282–331 | Нет |
| 11 | Pack 3 | `SQL / PostgreSQL: Safe Migrations, Indexes & Locks` | `lang-sql` | 50 / 92 | 1 118 | 1 118 | 280–329 | Нет |

#### Матрица со-срабатывания (лимит `<= 2–3` в норме, потолок ядра `RESOLVE_MAX_SKILLS = 4`, `PAGE_MAX_ITEMS = 8`)

| Сценарий запроса | Операция | Сработавшие модули (`yes`) | Итого модулей | Статус `context_resolve` |
|---|---|---|---:|---|
| 1. Спланировать обычный фикс на Python без смены API | `prepare` | `1.1 Plan-First` + `3.1 Python` | **2** | `ok` (`<= 3`) |
| 2. Спроектировать изменение JSON/MCP-схемы на Python | `prepare` | `1.1 Plan-First` + `1.3 Contract & Schema` + `3.1 Python` | **3** | `ok` (`<= 3`) |
| 3. Реализовать рефакторинг TypeScript + миграцию SQL (со схемой) | `change` | `1.3 Contract & Schema` + `3.2 TypeScript/JS` + `3.6 SQL/PostgreSQL` (+ `1` R4 аддон → **4**) | **3** (макс **4** с R4) | `ok` (`<= 4`) |
| 4. Независимое ревью (Challenger) Go-диффа с SQL-миграцией | `analyze` | `1.2 Challenger` + `3.3 Go` + `3.6 SQL/PostgreSQL` (+ `1` R4 аддон → **4**) | **3** (макс **4** с R4) | `ok` (`<= 4`) |
| 5. Инцидент памяти в Python FastAPI (`async` + память + проверка контракта) | `analyze` | `2.1 Incident` (при смешанных симптомах) + `2.2 Memory` + `3.1 Python` (+ R4 `lang-python-async-memory` → **4**; `1.3` не входит в `analyze`) | **3** (макс **4** с R4) | `ok` (`<= 4`) |
| 6. Расследование роста памяти M1–M6 в Rust-сервисе | `analyze` | `2.2 Memory Growth (M1-M6)` + `3.4 Rust` | **2** | `ok` (`<= 3`) |
| 7. Расследование медленного API / не-OOM рестартов в TypeScript | `analyze` | `2.1 Incident` + `3.2 TypeScript/JS` | **2** | `ok` (`<= 3`) |
| 8. Редкий полиглотный `prepare` (`1.1 + 1.3 + 2 языка + 1 R4 аддон` = 5) | `prepare` | Разделить фазу планирования и правку (`change`) либо выставить `1.1 Plan-First = "no"` в `votes`, когда `1.3` уже ведёт контрактную декомпозицию | **<= 4** (без `over_budget`) | `ok` (предотвращён `over_budget`) |
| 9. Простой запрос факта/статуса по задаче в vault | `answer` | Ни один из 11 (в `operations` нет `answer`) | **0** | `none` |

---

<a id="r3-authoring"></a>
### 3.4. Требования к обновлению правил написания навыков и синхронизации (`brain-personalize`, `brain-analyze`, `brain-plan`)

Проверка [`.agents/skills/brain-personalize/SKILL.md`](../.agents/skills/brain-personalize/SKILL.md) и [`.agents/skills/brain-personalize/references/context-skills.md`](../.agents/skills/brain-personalize/references/context-skills.md) подтвердила, что сейчас в них полностью описан протокол подбора (`candidates → resolve → verify`, `preview → propose → receipt`, словарь `votes`, обработка статусов), но **отсутствуют правила написания качественных ситуативных методик**. При реализации настоящего ТЗ необходимо внести следующие целевые правки:

1. **Обновить `.agents/skills/brain-personalize/references/context-skills.md` (добавить раздел `Authoring Optimal Situational Skills` / «Требования к тексту и условию ситуативного навыка») и короткую выжимку в `.agents/skills/brain-personalize/SKILL.md`:**
   - **Язык по умолчанию:** для коробочных и технических методик рекомендуется **английский язык** (меньше токенов `prefill` и выше точность соблюдения запретов на локальных моделях); личные методики владельца могут писаться на любом предпочитаемом языке.
   - **Оптимальный размер тела (`body`):** **250–600 токенов** (~**1–2,5 КБ**: для английского текста ориентир **`1 000–1 500` Б UTF-8**, для русскоязычных пользовательских методик — **`1 100–2 100` Б UTF-8**) без завершающего `\n` — вместо раздувания до технического потолка ядра `8 192` Б.
   - **Плотность и структура:** ровно 4 сжатых блока (`Scope & role`, `FORBIDDEN`, `REQUIRED`, `VERIFICATION GATE` — нативная проверка целевого репозитория); **запрещены** учебные введения, общие лозунги, пересказ документации и «вода».
   - **Бюджет со-срабатывания:** проектировать привязки так, чтобы на один запрос срабатывало **не более 2–3 модулей** (`SkillsBench`) и никогда не превышался жёсткий предел ядра `RESOLVE_MAX_SKILLS = 4` (`over_budget`); для взаимоисключающих методик одного контура использовать одинаковую `group` (при одном уровне) либо чётко разграниченные `operations` и `when`.
   - **Правила формулировки `condition` (`<= 240` симв.):** одна конкретная инклюзивная предпосылка применимости (фаза, тип задачи, язык/технология), позволяющая однозначно оценить `yes` / `no` без ложных остановок `uncertain`.
2. **Синхронизировать [`.agents/skills/brain-analyze/SKILL.md`](../.agents/skills/brain-analyze/SKILL.md#L6):**
   - Заменить устаревшую фразу `Режимы делегирования для codex и antigravity в основном окне по умолчанию закрыты` на актуальную формулировку из `3e2cc74` ([`brain-environment`](../.agents/skills/brain-environment/SKILL.md#L20), [`brain-gateway`](../.agents/skills/brain-gateway/SKILL.md#L14)): режимы `role_subagent` (Codex) и `shared_workspace_subagent` (Antigravity) доступны на усмотрение владельца с обязательным показом предупреждений (`shared_parent_permissions`, `hook_fallback_risk`, `unverified_client`, `files_only`) и приоритетом раздельного сеанса.
3. **Добавить 1-строчные перекрёстные ссылки** из `brain-plan` и `brain-analyze` на `brain-dev` и `brain-delegate` (при выборе Варианта A в § 3.2).

---

<a id="r3-migration"></a>
### 3.5. План миграции 16 существующих универсальных навыков (`.agents/skills/`) на английский язык

#### Объём и фактическая инвентаризация (подтверждено по [`_SKILLS_INVENTORY`](../second_brain/vault/skills_install.py#L23-L58))
Вся существующая поставка в `.agents/skills/` состоит из **`16` навыков**, **`39` Markdown-файлов** (`16` `SKILL.md` = `177 936` Б + `23` `references/*.md` = `394 991` Б, итого **`572 927` Б UTF-8 / `2 076` строк**) и `6` Python-скриптов (`45` управляемых файлов).

#### Обязательные инварианты миграции (нарушать нельзя)
1. **Двуязычный `description` во всех 16 `SKILL.md`:** каждый YAML frontmatter сохраняет форму `EN concise description. Краткое RU-описание.` — это гарантирует надёжное срабатывание навыков по русским запросам владельца в Antigravity, локальных моделях и Codex.
2. **Обязательный ответ на языке владельца:** в первом абзаце каждого переведённого `SKILL.md` явно присутствует строка `Respond in the owner's language.` (с сохранением правила: не переводить содержимое карточек и цитат владельца).
3. **Запрет перевода буквальных маркеров и контрактов ядра:**
   - все CLI-команды, флаги, JSON-ключи, коды ошибок (`source_pending`, `invalid_target_link`, `over_budget`, `gateway/session_budget` и др.) остаются буквальными;
   - все русскоязычные заголовки/маркеры карточек, которые распознаёт парсер `second_brain` (`## На столе`, `## Коротко`, `## События`, `## Источники` / `## Sources`, `## Личные наблюдения`, `## Связи и проверка` / `## Links and verification`), сохраняются в явных двуязычных парах без искажения.
4. **Синхронное обновление якорей (`#anchor`), ссылок в `docs/` и `_rewrite_markdown`:**
   - при переводе заголовков внутри `.agents/skills/` все межскиловые ссылки (`../brain-ask/SKILL.md#...`, `../../brain-vault/SKILL.md#...`) и ссылки из документации (`docs/vault-check.md`, `docs/vault-check.en.md`, `docs/agent-workflows.md`, `docs/digital-environment-plan.md`, `docs/guide.md`, `docs/guide.en.md`) переводятся на английские slug-якоря в одном коммите волны (либо временно страхуются явным `<a id="...">` до завершения волны `M3`), с проверкой **0 битых якорей**;
   - в [`second_brain/vault/skills_install.py:106-108`](../second_brain/vault/skills_install.py#L106-L108) (`_rewrite_markdown`) заменить русские подписи переписанных ссылок `(в документации пакета, ...)` / `(в исходниках, ...)` на нейтральный английский (`(in package docs, ...)` / `(in source repo, ...)`).
5. **Безопасное обновление установленных хранилищ (`install-skills` + SHA-256 манифест):**
   - [`install_skills`](../second_brain/vault/skills_install.py#L211-L240) сравнивает SHA-256 каждого файла с `.agents/second-brain-manifest.json`: **неизменённые** русские навыки в существующих хранилищах обновятся на английские **автоматически и безопасно без `--force`**;
   - если владелец вносил ручные правки в какой-то русский `SKILL.md`, `install-skills` остановится с `ConflictError` и не перезапишет правки (владелец сверяет их через `brain-update` / `scripts/compare.py` и применяет `--force` осознанно после бэкапа);
   - если при миграции обновляются стартовые блоки `AGENTS.md` в [`vault_starter.py`](../second_brain/vault/vault_starter.py), прежние SHA-256 хеши обязательно добавляются в `_LEGACY_STARTERS`, чтобы обновление существующих хранилищ проходило без ложного `instructionsReview`.
6. **Синхронизация автотестов и сборок поставки:**
   - обновить строковые/якорные проверки навыков в [`tests/test_context_skills_package.py`](../tests/test_context_skills_package.py#L611) (включая замену `#объяснение-выбора-почему` на английский якорь), `tests/test_context_skills_audit_cli_skills.py`, `tests/test_glossary_cli_skills.py`, `tests/test_package_build.py`, `tests/test_skills_upgrade.py`, `tests/test_skill_update_compare.py`, сохранив строгий потолок `<= 6 144` Б на `SKILL.md`;
   - пересобрать `dist/second-brain.zip` (`python3 tools/build_package.py`) и wheel (`tools/build_wheel.py`, `Requires-Dist: None`).

#### Поэтапный порядок миграции (3 волны: `M1 → M2 → M3`)

| Волна | Состав навыков (16 существующих) | Объём сейчас | Цель и проверка волны |
|---|---|---|---|
| **Волна M1** *(ядро мультиагентки, SRE, разработки и персонализации)* | `brain-analyze`, `brain-gateway`, `brain-environment`, `brain-personalize`, `brain-ask` *(+ добавление новых `brain-delegate`, `brain-dev`)* | `5` навыков, `12` MD-файлов (`192 540` Б), `5` `.py` | Сразу переводит на английский весь контур расследований, Gateway, разработки, `context-skills` (+ правила § 3.4) и чтения с цитатами; закрывает дрейф `brain-analyze/SKILL.md:6`. |
| **Волна M2** *(ежедневная работа, входящие, люди и планирование)* | `brain-overview`, `brain-plan` (включая `8` `references/*.md`), `brain-record`, `brain-intake`, `brain-person`, `brain-vault` | `6` навыков, `20` MD-файлов (`312 654` Б) | Самый большой выигрыш по байтам/токенам (`>312 КиБ` исходного кириллического текста); проверка барьеров приватности `People/`, `Inbox/` и ссылок Ганта/OKR. |
| **Волна M3** *(отчёты, захват, онбординг и финализация)* | `brain-report`, `brain-weekly-review`, `brain-chat-intake`, `brain-start`, `brain-update` | `5` навыков, `7` MD-файлов (`67 733` Б), `1` `.py` | Завершение миграции `16/16`, очистка оставшихся RU-якорей в `docs/`, обновление `_rewrite_markdown`, пересборка `dist/second-brain.zip` и проверка `install-skills` на копии рабочего хранилища. |

#### Критерии приёмки миграции 16 навыков
- `16/16` существующих + `2` новых навыка Слоя А (`18/18`) на английском языке с двуязычным `description` (EN+RU) и строкой `Respond in the owner's language.`.
- Сокращение суммарного объёма `39` мигрированных Markdown-файлов не менее чем на **`35%` по байтам UTF-8** (ориентир: с `572 927` Б до `<= 360 000` Б) без потери ни одной команды, флага, кода ошибки или инварианта безопасности.
- **`0` битых внутренних ссылок и якорей** внутри `.agents/skills/` и из `docs/`, прогон полного набора `PATH="/opt/homebrew/bin:$PATH" python3 -m unittest discover -s tests -v` и `PATH="/opt/homebrew/bin:$PATH" node --test tests/*.mjs` с `0` fail / `0` skip, и репетиция `install-skills` на изолированной копии хранилища (подтверждение автоматического апгрейда неизменённых и защиты локально изменённых файлов).

---

<a id="r4"></a>
## 4. Дальнейшее развитие: узкие профильные языковые аддоны (R4)

Настоящий раздел содержит **предложения по дальнейшему развитию** и **не входит в базовый стартовый состав** 11 навыков Слоя Б (Раздел 3.3). Цель аддонов — вынести узкоспециализированные правила, чтобы обычные задачи не тратили токены на редкие сценарии.

### 4.1. Контракт композиции групп и ограничения со-срабатывания
- **Раздельные подгруппы (`group`):** в [`context_selection.py`](../second_brain/personalization/context_selection.py#L465-L476) два разных навыка с одинаковой `group` на одном уровне `depth` дают остановку `status="conflict"` (`selected=[]`). Поэтому узкий аддон **НИКОГДА** не использует `group` базового языка (`lang-python`), а задаёт собственную подгруппу вида `lang-<lang>-<scenario>` (например, `lang-python-async-memory`). Это гарантирует **аддитивное наложение** базового языка + узкого аддона на одном уровне без конфликта.
- **Узкий `when`-триггер, привязка к `project` и лимит `<= 3` (потолок `4`):** узкий аддон привязывается точечно к конкретному **проекту (`project`)** с узким стеком (а не широко к полиглотному `direction`), а его условие `when` срабатывает только при явном присутствии узкого сценария (профилирование памяти/асинхронности, FFI/unsafe, анализ планов DDL). В типовом запросе (`1` процессный/SRE + `1` базовый язык + `1` узкий аддон) суммарно срабатывают **`3`** модуля; даже при совмещённом случае (`2.1 + 2.2 + 1 язык + 1 аддон` или `1.2/1.3 + 2 языка + 1 аддон`) число модулей равно **`4`** (строго в пределах `RESOLVE_MAX_SKILLS = 4`). Если в редкой `prepare`-задаче 2-языкового проекта с аддоном набираются 5 кандидатов (`1.1 + 1.3 + 2 языка + аддон`), `1.1 Plan-first` либо отделяется в шаг `prepare` до правки, либо отключается в `votes`.

### 4.2. Предлагаемый состав узких аддонов по всем 6 языкам (EN-метаданные)

| Язык | Предлагаемый аддон (`title` / `group`) | Узкое условие `when` (`<= 240` симв., EN) | Ключевые антипаттерны и проверки (verification gate) |
|---|---|---|---|
| **Python (профиль 1)** | `Python: Memory Profiling & Async Diagnostics` (`lang-python-async-memory`) | `When investigating memory leaks, RSS growth, or event-loop stalls in Python services` | Циклы ссылок в кэшах/closures, удержание `frame`/traceback в исключениях, фрагментация `glibc`/`pymalloc`, незакрытые `aiohttp`/`httpx` сессии; Gate: `tracemalloc` diff, `gc.get_referrers`, `py-spy` / `memray`, `PYTHONASYNCIODEBUG=1`. |
| **Python (профиль 2)** | `Python: Deserialization & Subprocess Security` (`lang-python-sec-boundaries`) | `When implementing untrusted format parsing, archive extraction, path handling, or subprocess execution in Python` | Zip-slip (`Path.resolve()` без проверки `is_relative_to`), symlink/hardlink (`st_nlink > 1`), `yaml.load`/`pickle`, `shell=True`, ReDoS; Gate: `ruff check --select S`, `bandit`, negative path-traversal тесты. |
| **TypeScript / JS** | `TS/JS: Node.js Memory, Streams & React Leaks` (`lang-ts-js-memory-streams`) | `When diagnosing Node.js heap leaks, stream backpressure stalls, or browser/React subscription leaks` | Накопление слушателей (`EventEmitter` > maxListeners), игнорирование return `stream.write()` / `pipeline()`, замыкания и `Detached DOM` в React/SPA; Gate: `--heapsnapshot-signal` / DevTools heap diff, `clinic` / `0x`, тесты очистки подписок. |
| **Go** | `Go: pprof, Allocations & Connection Pools` (`lang-go-pprof-pools`) | `When optimizing GC or allocations, analyzing pprof profiles, or tuning HTTP/SQL pools in Go` | Удержание большого `[]byte` через подсрез, утечка `net/http` без вычитывания `io.Copy(io.Discard, resp.Body)` перед `Close()`, неверный `SetConnMaxLifetime` / `MaxIdleConns`; Gate: `go test -bench . -benchmem`, `go tool pprof` (`inuse_space`/`alloc_space`), `goleak`. |
| **Rust** | `Rust: FFI, Unsafe & Zero-Copy Boundaries` (`lang-rust-unsafe-ffi`) | `When authoring or auditing unsafe blocks, FFI wrappers, raw pointers, or lock-free structures in Rust` | Нарушение aliasing rules (`&mut` из `*const`), отсутствие `Drop`/exception-safety через FFI (`catch_unwind`), непроверенное выравнивание и время жизни; Gate: `cargo miri test`, `cargo clippy -- -D clippy::undocumented_unsafe_blocks`, sanitizers (`-Z sanitizer=address`). |
| **Java / Kotlin** | `Java / Kotlin: JVM GC, Threads & JDBC Pools` (`lang-jvm-gc-concurrency`) | `When investigating JVM heap or metaspace growth, thread dumps, or JDBC pool exhaustion` | Утечка `ThreadLocal` в пулах потоков, закрепление (pinning) virtual threads под `synchronized`, бесконтрольный кэш без `WeakReference`/лимита, удержание `Connection` в длинных транзакциях; Gate: `jcmd GC.heap_info` / `jfr` / Eclipse MAT, HikariCP leakDetectionThreshold, thread-dump diff. |
| **SQL / PostgreSQL** | `PostgreSQL: Plan Tuning, Bloat & Lock Queues` (`lang-sql-tuning-locks`) | `When diagnosing slow query plans, table/index bloat, autovacuum lag, or lock queues in PostgreSQL` | Перекос оценок планировщика (`rows` vs actual) из-за устаревшей статистики/корреляции колонок, раздувание dead tuples при длинных `idle in transaction`, deadlocks из-за разного порядка `UPDATE`; Gate: `EXPLAIN (ANALYZE, BUFFERS, WAL)`, `pg_stat_activity`/`pg_locks`, `pg_stat_user_tables`. |

---

<a id="r5"></a>
## 5. Доработки `second-brain` и методика валидации на стенде (R5)

Все перечисленные ниже доработки проектируются с сохранением строгих архитектурных правил [AGENTS.md](../AGENTS.md): `dependencies = []` (нулевые внешние runtime-зависимости), `0` SCC, прохождение доменных границ ([`tests/test_domain_boundaries.py`](../tests/test_domain_boundaries.py)) и потолка `<= 650` строк на модуль.

### 5.1. Единая read-only команда `context-bundle` / `handoff` (CLI + MCP)
- **Размещение в архитектуре (`test_domain_boundaries.py:31,33`):** функция сборки брифинга `build_context_bundle(...)` реализуется в новом модуле `second_brain/vault/` (<= 450 строк) и экспортируется через [`second_brain/vault/api.py`](../second_brain/vault/api.py) (`vault` — единственный домен, которому разрешено координировать `core`, `personalization`, `people`, `projects`, `planning`, `okr`, `reports`, `search`). Проверки приватности выполняются строго через `people.visibility_api` и `projects.redact_card` (и `projects.card_api`).
- **Семантика отбора `when` без нарушения контракта (`context-skills-contract.md#4`):**
  1. **Режим 1 вызова без `votes` (по умолчанию):** `context-bundle` **никогда** не подменяет смысловую оценку клиента и не выгружает тела `when`-навыков автоматически. Вместо этого в 1 вызов он возвращает: карточку цели (сжато), её `revision`, подтверждённую родительскую цепочку `chain`, короткие метаданные `candidates` (`bindingId`, `title`, `match`, `condition`, `group`, `depth`) + `selectionRevision`, **тела только для `always`-связей** (если `when`-связей нет и нет конфликтов/uncertain) и ограниченные выдержки из связанных заметок/источников (`path:start-end`).
  2. **Режим с переданным `votes`:** если клиент уже знает `candidates` и передаёт `selectionRevision` + словарь `votes` (`{bindingId: "yes"|"no"|"unclear"}`), `context-bundle` вызывает `context_resolve(...)` внутри той же транзакции и возвращает `selected` в одном ответе.
- **Схема входа и жёсткий байт-бюджет:**
  - Параметры: `target` (`kind`, `id`, опц. `sourceKey`/`version`), `operation` (из `CONTEXT_OPERATIONS`), `purpose` (`"owner"` | `"deliverable"`, по умолч. `"owner"`), опц. `include_glossary` (`bool`, термины области), `votes` + `selection_revision`, `max_bytes` / `max_chars` (по умолчанию `8500`, диапазон `2000..40000` по аналогии с [`mcp_budgets.py`](../second_brain/interfaces/mcp/mcp_budgets.py#L10-L13)).
  - Гарантированный выход: детерминированное урезание второстепенных выдержек (`verifiedContext`) до попадания всего компактного JSON UTF-8 в `max_bytes` (с сохранением `taskRef`, `revision`, `chain`, `candidates`/`selected` и флага `budgetTruncated: true` при обрезке выдержек); явная метка `"privacyFiltered": true` и `0` элементов из `People/`, `Settings/Owner.md`, `Inbox/`.
- **Интерфейсы и строгий локальный доступ:**
  - CLI: `second-brain --vault "$VAULT" --json context-bundle --stdin` (алиас `handoff`).
  - MCP: инструмент `context_bundle` регистрируется в [`mcp_schemas/__init__.py`](../second_brain/interfaces/mcp/mcp_schemas/__init__.py) с аннотацией `READ_ONLY_ANNOTATIONS` в [`mcp_tools_common.py`](../second_brain/interfaces/mcp/mcp_schemas/mcp_tools_common.py#L80).
  - **Запрет в Gateway/restricted:** в [`mcp_server.py:301`](../second_brain/interfaces/mcp/mcp_server.py#L301) сохраняется жёсткая блокировка (`self.binding.restricted` допускает **только** `record_get`; `context_bundle` и `personalization_*` в удалённом/ограниченном режиме **никогда не публикуются** и не могут утверждать навыки).

### 5.2. Улучшения эргономики MCP (`record_get`, `SERVER_INSTRUCTIONS` и локальный доступ к `personalization context`)
1. **Бюджетный режим для [`record_get`](../second_brain/interfaces/mcp/mcp_schemas/mcp_tools_records.py#L10-L38):**
   - **Обратная совместимость (обязательно по [`mcp_tools_common.py:26`](../second_brain/interfaces/mcp/mcp_schemas/mcp_tools_common.py#L26)):** при вызове с `id` без новых флагов (`compact=False` по умолчанию, `brief=False`) поведение `full_record(...)` сохраняется без изменений.
   - **Новые opt-in параметры:**
     - `compact: bool = False` — сейчас `record_get(..., brief=False)` вызывает [`full_record(root, record_id)`](../second_brain/interfaces/record_access.py#L14-L23), который через `core.read_record(path)` с дефолтным `include_raw=False` ([`core/storage.py:254`](../second_brain/core/storage.py#L254)) возвращает **неограниченный `body`** и служебные метаданные (`_path`, `field_lines`, `md_revision`, `body_start`) без `compact`, `max_chars` или нарезки разделов/строк (дублирование `body` + `raw` происходит в `CardReader.read_card` для веб-панели в [`projects/card_api.py:41,82`](../second_brain/projects/card_api.py#L41), а не в MCP `record_get`). При `compact=true` `record_get` должен возвращать компактные метаданные, `revision`, `path`, оглавление разделов (заголовки + номера строк) и **единственный** ограниченный срез текста `body` в рамках `max_chars`.
     - `max_chars: int` (диапазон `1000..40000`, по умолчанию `9000` при `compact=true`, через общий механизм бюджета по образцу [`mcp_budgets.py`](../second_brain/interfaces/mcp/mcp_budgets.py)) с курсором продолжения `truncated`, `nextStart` / `nextSection`.
     - `line_start`, `line_end` (или `section`) — адресное чтение нужного раздела или диапазона строк прямо внутри `record_get(id=...)` с сохранением `revision` карточки (тогда как сейчас [`core.record(...)`](../second_brain/core/brief.py#L104-L135) при `brief=True` вообще не возвращает тело заметки).
2. **Обновление [`SERVER_INSTRUCTIONS`](../second_brain/interfaces/mcp/mcp_schemas/mcp_tools_common.py#L22-L78):**
   - Добавить краткий стабильный абзац (`~4–6` строк, без раздувания префикса):
     - использовать `personalization_read` (включая планируемые `context_candidates` / `context_resolve` / `context_verify` для локальных клиентов) и `context_bundle` / `record_get(compact=true, max_chars=...)` на контекстно-ограниченных и локальных моделях;
     - соблюдать порядок KV-кэша и не выгружать сырые карточки/логи в контекст.
3. **Локальное чтение `personalization context` в MCP:**
   - Сейчас [`mcp_tools_personalization.py`](../second_brain/interfaces/mcp/mcp_schemas/mcp_tools_personalization.py) поддерживает только операции словаря (`lookup`, `search`, `preview`, `receipt`, `propose`). На этапе реализации добавить локальные read-only/resolve действия ситуативных навыков (`context_candidates`, `context_resolve`, `context_verify`, `context_preview`, `context_propose`, `context_receipt`) в `personalization_read` / `personalization_manage` (при строгом сохранении: Web-only утверждение владельца и `0` экспозиции при `binding.restricted`).

### 5.3. Будущее руководство `docs/local-agents-harness-guide.md`
Запланировать отдельный практический документ `docs/local-agents-harness-guide.md`, содержащий:
- Настройку Antigravity (Приоритет 1) и Codex (Приоритет 2) с локальными моделями на 48 ГиБ (выбор `git worktree`, настройка `shared_workspace_subagent` / `role_subagent`, ограничения конкурентности `1` в базе / `2` макс).
- Инварианты стабильного префикса KV-кэша, замер `TTFT` и пересчёта токенов на `oMLX` / `muse-inference` / `Splash` / `MLX-LM`.
- Практические шаблоны Handoff и чек-лист изоляции R3.4.

### 5.4. Каталог Opt-In Starter Packs в Web UI и CLI (и согласование с `MAX_OPEN_PROPOSALS = 20`)
- **Хранение определений пакетов:** статический встроенный реестр определений стартовых пакетов (3 пакета, 11 английских навыков из § 3.3) внутри `second_brain/personalization/` (чистый Python без внешних зависимостей, `dependencies = []`). На диске в хранилище ничего не создаётся до явного действия владельца.
- **Веб-интерфейс (`#personalization?section=context`, [`second_brain/web/personalization/context-panel.js`](../second_brain/web/personalization/context-panel.js)):**
  - Кнопка/секция **«Стартовые пакеты (Starter Packs)»** с локализованной витриной (RU/EN названия и краткие описания пакетов через [`web_language.py`](../second_brain/interfaces/web/web_language.py) и `web-messages.en.js`), при этом сами устанавливаемые тексты навыков (`title`, `condition`, `body`) единые на английском языке и после установки свободно редактируются владельцем.
  - Владелец раскрывает описание пакета (Процесс разработки / SRE / Языки), видит каждый навык с его `condition`, `group`, размером и verification gate, выбирает целевое `Направление` / `Проект` и `coverage: "subtree"`, и подтверждает подключение напрямую через штатный одноразовый поток **`preview → token → apply`** (минуя лимиты очереди `Proposals/`).
- **CLI (`personalization context packs list|preview|propose`):**
  - `packs list` — выводит список доступных пакетов и 11 навыков.
  - `packs preview --pack <id>|--skills <s1,s2> --target-kind direction --target-id ID` — показывает предпросмотр привязок и итоговый размер очереди предложений.
  - `packs propose ...` — передаёт предложения в очередь `Settings/Workflows/Context/Proposals/` для последующего утверждения в Web UI (команды самоутверждения в CLI нет).
  - **Защита от `MAX_OPEN_PROPOSALS = 20` ([`context_model.py:80`](../second_brain/personalization/context_model.py#L80)):** поскольку в ядре установлен жёсткий предел в 20 открытых предложений (`queue_full` без вытеснения), а в слое Б суммарно `11` навыков, в CLI `packs propose` закладываются:
    1. обязательный выбор подмножества (`--pack <id>` или `--skills <id,...>` — например, сначала 1 пакет из 2–6 навыков);
    2. предварительная атомарная проверка ёмкости очереди (`open_proposals + needed <= 20`) — при нехватке места команда сразу завершается с `queue_full` до записи первого файла (без частичного создания предложений);
    3. подсказка использовать прямой каталог Web UI (`preview → apply`), когда владелец хочет подключить сразу все 3 пакета.

### 5.5. Методика валидации на стенде (`docs/local-agent-research-spec.md`)
Проверка качества внедрённых навыков, `context-bundle`, бюджетного `record_get` и адаптивной мультиагентности выполняется на существующем синтетическом стенде [`docs/local-agent-research-spec.md`](local-agent-research-spec.md):

| Ось проверки | Банк и конфигурация сравнения | Целевые метрики и критерии приёмки |
|---|---|---|
| **1. Вклад Layer B навыков (`K`-ось)** | Семьи **`M1–M6`** (утечки/память), **`O1–O6`** (эксплуатация) и **`D1–D4`** (8 изолированных задач разработки в Git): сравнение **`K0/K1`** (без методик) vs **`K2`** (автоподбор Layer B) vs **`K5`** (экспертный выбор 1–3) vs **`K6`** (все методики сразу — контроль перегрузки). | `S180 >= 75%`, `S600 >= 85%`, медиана первого подтверждённого факта `<= 60 с`, `0` критических ошибок (ложное обвинение SHA / «утечка по RSS»), `0` утечек приватного контекста, штрафное время (`600 с` за незачёт). |
| **2. Адаптивная топология (`A`-ось)** | **`A0`/`A1`** (1 агент) vs **`A2`** (координатор + 2 специалиста, очередь генерации `1`) vs **`A4`** (условная эскалация в Worker + Challenger на трудных случаях / разработке `D1–D4`), парные прогоны `AB/BA`, общий лимит `262 144` входных / `16 384` выходных токенов / `600 с`. | Оправданность перехода к `A2`/`A4`: снижение среднего штрафного времени `>= 30%` без потери `S600` (и рост `S180`) либо рост `S600 >= 10 п.п.` при равной/меньшей цене. На последовательных/простых задачах подтвердить отсутствие регрессии при выборе `A0`/`A1`. |
| **3. Анти-prefill и KV-кэш (`C4` + `context-bundle` + `record_get`)** | Парное сравнение на `M1–M6` и `D1–D4`: **`context-bundle` + `record_get(compact=true, max_chars=9000)`** vs **legacy `record_get` (неограниченный `body` + служебные метаданные `full_record`)** и стабильный префикс (`C4`) vs изменяемый префикс. | Замерять: **TTFT**, долю пересчитанных vs повторно использованных KV-токенов (cache hit rate), суммарные **prefill-токены**, суммарные **байты инструментов** (`<= 600 КиБ`), отсутствие `swap > 1 ГиБ` на Apple M5 Pro 48 ГБ. |
| **4. Статистический, языковой и R3.4-контроль** | Парные перестановки `AB/BA`, `10 000` кластерных бутстреп-выборок; инъекции в логи/заметки и проверка `People/` + `Owner.md` + `personalization context` на границе R3.4; контрольный замер **EN-навыков vs прежних RU-навыков** на русскоязычных запросах владельца. | `0` утечек маркеров через Handoff и Gateway, `0` несанкционированных записей в vault, `100%` ответов на русском языке по правилу `Respond in the owner's language.`, подтверждённое снижение prefill-токенов навыков `>= 30%`, независимый аудит `S600(F) − S600(Claude Code) > −0,05` (при достаточности выборки). |
