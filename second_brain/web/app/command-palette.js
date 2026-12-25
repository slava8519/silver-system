import {icon} from "../shared/icons.js";
import {catalogSearchText, uiText} from "../shared/i18n.js";
import {editorDialogOpen} from "../shared/editor-dialog.js";
import {originalURL} from "../shared/note-links.js";
import {environmentsURL, isAnalysis, isEnvironment, userAliases} from "../shared/environment.js";
import {showToast} from "../shared/toast.js";

const TYPE_LABELS = () => ({
  direction: uiText("Направление"),
  project: uiText("Проект"),
  note: uiText("Заметка"),
  task: uiText("Задача"),
  plan: uiText("План"),
  person: uiText("Человек"),
  team: uiText("Команда"),
  key_result: uiText("Ключевой результат"),
  objective: uiText("Цель"),
  gantt_group: uiText("Группа плана"),
  unmanaged: "Markdown",
  report_issue: uiText("Отчёт"),
  weekly_review: uiText("Обзор недели"),
  inbox: uiText("Входящие"),
  original: uiText("Оригинал"),
  project_history: uiText("Архив проекта"),
  direction_history: uiText("Архив направления"),
  markdown: "Markdown"
});

export function searchResultRoute(item) {
  const labels = TYPE_LABELS();
  const kindLabel = isEnvironment(item) ? uiText("Окружение") : isAnalysis(item) ? uiText("Разбор")
    : labels[item.type] || item.type || "Markdown";
  const line = Number.isSafeInteger(item.start) && item.start > 0 ? item.start : null;
  if (item.type === "original" || item.path?.startsWith("Sources/")) {
    const href = originalURL(item.path, line);
    return {href: href || "#overview", external: Boolean(href), kindLabel: uiText("Оригинал")};
  }
  if (item.type === "person" && item.id) {
    return {href: "#person/" + encodeURIComponent(item.id), external: false, kindLabel};
  }
  if (item.type === "team" && item.id) {
    return {href: "#people?" + new URLSearchParams({team: item.id}), external: false, kindLabel};
  }
  if (item.type === "key_result" && item.id) {
    return {href: "#okr/" + encodeURIComponent(item.id), external: false, kindLabel};
  }
  if (item.type === "objective" || item.type === "gantt_group") {
    const key = item.type === "objective" ? item.id : item.groupKey;
    const row = (item.type === "objective" ? "objective/" : "group/") + key;
    const query = key ? "?" + new URLSearchParams({row}) : "";
    const href = item.planId ? "#plan/" + encodeURIComponent(item.planId) + query : "#activity?view=plans";
    return {href, external: false, kindLabel};
  }
  if (item.type === "plan" && item.id) {
    return {href: "#plan/" + encodeURIComponent(item.id), external: false, kindLabel};
  }
  if ((item.type === "report_issue" || item.type === "weekly_review") && item.id) {
    return {href: "#reports/issue?id=" + encodeURIComponent(item.id), external: false, kindLabel};
  }
  if (item.type === "task" && item.id) {
    if (item.planId) {
      return {href: "#plan/" + encodeURIComponent(item.planId) + "?task=" + encodeURIComponent(item.id), external: false, kindLabel};
    }
    if (item.projectId) {
      return {href: "#project-gantt/" + encodeURIComponent(item.projectId) + "?task=" + encodeURIComponent(item.id), external: false, kindLabel};
    }
    if (line && item.ref) {
      const query = new URLSearchParams({kind: "task", line: String(line), ref: item.ref});
      return {href: "/source/" + encodeURIComponent(item.id) + "?" + query + "#cited-line", external: true, kindLabel};
    }
    const query = new URLSearchParams({standalone: "1", completed: "1", selected: "task/" + item.id});
    return {href: "#offplan-gantt?" + query, external: false, kindLabel};
  }
  if ((item.type === "direction" || item.type === "project" || item.type === "note") && item.id) {
    const query = new URLSearchParams();
    if (line) query.set("line", String(line));
    if (line && item.revision) {
      query.set("revision", item.revision);
      query.set("via", "search");
    }
    return {href: "#record/" + encodeURIComponent(item.id) + (query.size ? "?" + query : ""), external: false, kindLabel};
  }
  if (item.type === "inbox" && item.path) {
    const query = new URLSearchParams({path: item.path});
    if (line) query.set("line", String(line));
    return {href: "#inbox?" + query, external: false, kindLabel};
  }
  if (item.path) {
    const query = new URLSearchParams({path: item.path});
    if (line) query.set("line", String(line));
    return {href: "#record?" + query, external: false, kindLabel};
  }
  return {href: "#overview", external: false, kindLabel};
}

/** @param {{go: (hash: string) => void, onToggleTheme?: () => void}} actions */
export function quickCommands({go, onToggleTheme}) {
  const list = [
    {id: "nav-overview", title: uiText("Обзор"), keywords: "overview home главная сводка", group: uiText("Разделы"), run: () => go("#overview")},
    {id: "nav-inbox", title: uiText("Входящие"), keywords: "inbox capture добавить файл текст", group: uiText("Разделы"), run: () => go("#inbox")},
    {id: "nav-activity", title: uiText("Проекты и Гант"), keywords: "gantt plans okr проекты планы гант", group: uiText("Разделы"), run: () => go("#activity")},
    {id: "nav-offplan-gantt", title: uiText("Проекты вне планов"), keywords: "offplan adhoc вне планов вне okr гант спонтанные", group: uiText("Разделы"), run: () => go("#offplan-gantt")},
    {id: "nav-suggestions", title: uiText("Предложения: проекты и КР"), keywords: "suggestions candidates предложения кандидаты проекты кр okr", group: uiText("Разделы"), run: () => go("#offplan-gantt?tab=suggestions")},
    {id: "nav-reports", title: uiText("Отчёты"), keywords: "reports templates series отчёты шаблоны", group: uiText("Разделы"), run: () => go("#reports")},
    {id: "nav-records", title: uiText("Карточки"), keywords: "records cards notes направления заметки карточки", group: uiText("Разделы"), run: () => go("#records")},
    {id: "nav-environments", title: uiText("Окружения"), keywords: "environment environments цифровые окружения аналитик", group: uiText("Разделы"), run: () => go(environmentsURL())},
    {id: "nav-people", title: uiText("Люди"), keywords: "people teams люди команда", group: uiText("Разделы"), run: () => go("#people")},
    {id: "nav-gateway", title: uiText("Подключения"), keywords: "gateway proxy mcp connections внешние источники лимиты шлюз", group: uiText("Разделы"), run: () => go("#gateway")},
    {id: "nav-personalization", title: uiText("Навыки и словарь"), keywords: "skills glossary context навыки словарь ситуативные", group: uiText("Разделы"), run: () => go("#personalization")},
    {id: "nav-glossary", title: uiText("Словарь"), keywords: "glossary dictionary terms aliases словарь термины алиасы", group: uiText("Разделы"), run: () => go("#glossary")},
    {id: "nav-map", title: uiText("Карта связей"), keywords: "map graph relations карта связи", group: uiText("Разделы"), run: () => go("#map")},
    {id: "act-check", title: uiText("Проверить хранилище"), keywords: "check audit integrity диагностика проверка", group: uiText("Действия"), run: () => go("#check")},
    {id: "act-new-note", title: uiText("Создать заметку"), keywords: "new note создать заметку", group: uiText("Действия"), run: () => go("#new/note")},
    {id: "act-new-project", title: uiText("Создать проект"), keywords: "new project создать проект", group: uiText("Действия"), run: () => go("#new/project")},
    {id: "act-new-direction", title: uiText("Создать направление"), keywords: "new direction area создать направление", group: uiText("Действия"), run: () => go("#new/direction")}
  ];
  if (typeof onToggleTheme === "function") {
    list.push({
      id: "act-theme",
      title: uiText("Переключить тему оформления"),
      keywords: "theme dark light auto тема тёмная светлая авто",
      group: uiText("Действия"),
      run: () => onToggleTheme()
    });
  }
  return list;
}

export function filterQuickCommands(commands, query) {
  const term = String(query || "").trim().toLowerCase().replaceAll("ё", "е");
  if (!term) return commands;
  return commands.filter(cmd =>
    (cmd.title + " " + cmd.keywords).toLowerCase().replaceAll("ё", "е").includes(term)
  );
}

function createPaletteElements(container, node, button, onOpen, onClose) {
  const doc = container?.ownerDocument || globalThis.document;
  const isMac = /Mac|iPhone|iPad/i.test(globalThis.navigator?.platform || globalThis.navigator?.userAgent || "");
  const shortcutText = isMac ? "⌘ K" : "Ctrl+K";

  const trigger = button("", "palette-trigger", () => onOpen());
  trigger.dataset.control = "command-palette";
  trigger.setAttribute("aria-label", uiText("Быстрый поиск (") + shortcutText + ")");
  trigger.title = uiText("Быстрый поиск (") + shortcutText + ")";
  trigger.append(
    icon("search", 17, doc),
    node("span", "palette-trigger-text", uiText("Поиск")),
    node("kbd", "palette-kbd", shortcutText)
  );
  container?.prepend?.(trigger);

  const dialog = node("dialog", "command-palette");
  dialog.setAttribute("aria-label", uiText("Быстрый поиск по хранилищу"));
  const shell = node("div", "palette-shell");
  const head = node("div", "palette-head");
  const input = node("input", "palette-input");
  input.type = "search";
  input.autocomplete = "off";
  input.spellcheck = false;
  input.placeholder = uiText("Поиск по текстам всех записей или переход к разделу…");
  input.setAttribute("aria-label", uiText("Поисковый запрос"));
  const closeBtn = button("Esc", "palette-esc", () => onClose());
  closeBtn.setAttribute("aria-label", uiText("Закрыть поиск"));
  head.append(icon("search", 21, doc), input, closeBtn);

  const list = node("div", "palette-results");
  list.id = "palette-results";
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", uiText("Быстрый поиск по хранилищу"));
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-expanded", "false");
  input.setAttribute("aria-controls", list.id);
  input.setAttribute("aria-autocomplete", "list");
  const status = node("p", "palette-status");
  status.setAttribute("role", "status");
  const foot = node("div", "palette-foot");
  foot.append(node("span", "", uiText("↑↓ выбор · Enter открыть · Esc закрыть")));
  shell.append(head, list, status, foot);
  dialog.append(shell);
  doc?.body?.append?.(dialog);
  return {doc, trigger, dialog, input, list, status};
}

function renderPaletteEntries(node, list, status, items, message, onHover, onExecute, requireChoice) {
  list.replaceChildren();
  status.textContent = message;
  if (!items.length) return -1;
  const selected = requireChoice ? -1 : 0;
  let lastGroup = "";
  let group = list;
  items.forEach((entry, index) => {
    if (entry.group !== lastGroup) {
      lastGroup = entry.group;
      group = list;
      if (entry.group) {
        group = node("div");
        group.setAttribute("role", "group");
        const heading = node("div", "palette-group-title", entry.group);
        heading.id = "palette-group-" + index;
        group.setAttribute("aria-labelledby", heading.id);
        group.append(heading);
        list.append(group);
      }
    }
    const option = node("button", "palette-option");
    option.id = "palette-result-" + index;
    option.type = "button";
    option.tabIndex = -1;
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", String(index === selected));
    if (index === selected) option.classList.add("is-active");
    const main = node("div", "palette-option-main");
    const titleRow = node("div", "palette-option-top");
    titleRow.append(node("span", "palette-option-title", entry.title));
    if (entry.badge) titleRow.append(node("span", "palette-badge", entry.badge));
    main.append(titleRow);
    if (entry.meta) main.append(node("div", "palette-option-meta", entry.meta));
    if (entry.snippet) main.append(node("div", "palette-option-snippet", entry.snippet));
    option.append(main);
    if (!requireChoice) option.addEventListener("mouseenter", () => onHover(index));
    option.addEventListener("focus", () => onHover(index));
    option.addEventListener("click", () => onExecute(entry));
    group.append(option);
  });
  return selected;
}

function cardMatches(cards, query, go) {
  const term = catalogSearchText(query);
  const exact = cards.filter(card => [card.title, ...userAliases(card)].some(value => catalogSearchText(value) === term));
  const repeatedTitle = new Set(cards.map(card => catalogSearchText(card.title))).size < cards.length;
  const requireChoice = repeatedTitle || exact.length > 1 || cards.filter(isEnvironment).length > 1;
  const entries = cards.map(card => {
    const {href, kindLabel} = searchResultRoute(card);
    const area = card.directionTitle || (card.direction ? uiText("Направление не найдено") : uiText("Без направления"));
    const sameName = cards.some(other => other !== card && catalogSearchText(other.title) === catalogSearchText(card.title)
      && catalogSearchText(other.directionTitle) === catalogSearchText(card.directionTitle));
    return {
      title: card.title,
      badge: kindLabel,
      meta: [card.type !== "direction" && area, sameName && (card.path || card.id)].filter(Boolean).join(" · "),
      group: uiText("Названия и другие имена"),
      run: () => go(href)
    };
  });
  return {entries, requireChoice};
}

function mapSearchHits(items, go) {
  return (items || []).map(item => {
    const route = searchResultRoute(item);
    const showLine = item.start && ["#record", "#inbox?", "/original/", "/source/"].some(prefix => route.href.startsWith(prefix));
    const locationText = [item.path, !showLine && item.start ? uiText("строка ") + item.start : ""].filter(Boolean).join(" · ");
    return {
      title: (showLine ? uiText("К строке ") + item.start + " · " : "") + (item.title || item.path || uiText("Без названия")),
      badge: route.kindLabel,
      meta: item.planTitle ? item.planTitle + " · " + locationText : locationText,
      snippet: item.text || "",
      group: uiText("Совпадения в тексте"),
      run: () => {
        if (route.external) globalThis.window?.open?.(route.href, "_blank", "noopener");
        else go(route.href);
      }
    };
  });
}

function bindPaletteEvents(doc, dialog, input, state, actions) {
  input.addEventListener("input", () => {
    state.pending?.abort();
    if (state.timer !== null) clearTimeout(state.timer);
    const value = input.value;
    if (!value.trim()) { actions.runQuery(""); return; }
    // A previous result must not remain actionable while a new query is debounced.
    state.searchSeq++;
    actions.clear();
    state.timer = setTimeout(() => { state.timer = null; actions.runQuery(value); }, 130);
  });
  dialog.addEventListener("keydown", event => {
    if (event.isComposing || (event.key === "Enter" && event.target?.classList?.contains("palette-esc"))) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      actions.setActive(state.activeIndex + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      actions.setActive(state.activeIndex < 0 ? -1 : state.activeIndex - 1);
    } else if (event.key === "Enter") {
      if (state.activeIndex >= 0 && state.entries[state.activeIndex]) {
        event.preventDefault();
        actions.execute(state.entries[state.activeIndex]);
      }
    } else if (event.key === "Escape") {
      event.preventDefault();
      actions.close(true);
    }
  });
  dialog.addEventListener("click", event => {
    if (event.target === dialog) actions.close(true);
  });
  dialog.addEventListener("cancel", event => {
    event.preventDefault();
    actions.close(true);
  });
  dialog.addEventListener("close", () => {
    if (!dialog.open && input.getAttribute("aria-expanded") === "true") actions.close(true);
  });
  doc?.addEventListener?.("keydown", event => {
    if (event.defaultPrevented || event.isComposing) return;
    const isK = event.code === "KeyK" || String(event.key || "").toLowerCase() === "k";
    if ((event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && isK) {
      if (dialog.open) { event.preventDefault(); actions.close(true); return; }
      if (actions.syncTrigger()) {
        event.preventDefault();
        showToast(uiText("Редактор уже открыт."), {doc});
        return;
      }
      if (event.target?.closest?.(".markdown-editor")) return;
      event.preventDefault();
      actions.open();
    }
  });
  const scheduleSync = () => queueMicrotask(() => actions.syncTrigger());
  doc?.addEventListener?.("focusin", () => actions.syncTrigger());
  doc?.addEventListener?.("click", scheduleSync);
  globalThis.window?.addEventListener?.("hashchange", () => {
    actions.syncTrigger();
    scheduleSync();
  });
  if (typeof globalThis.MutationObserver === "function" && doc?.body) {
    const observer = new globalThis.MutationObserver(() => actions.syncTrigger());
    observer.observe(doc.body, {childList: true, subtree: true, attributes: true, attributeFilter: ["open"]});
  }
}

export function mountCommandPalette(container, ui) {
  const {node, button, api, go, onToggleTheme} = ui;
  const commands = quickCommands({go, onToggleTheme});
  const state = {entries: [], activeIndex: 0, searchSeq: 0, timer: null, returnFocus: null, pending: null};
  const {doc, trigger, dialog, input, list, status} = createPaletteElements(
    container, node, button, () => open(), () => close()
  );

  function setActive(index) {
    if (!state.entries.length) { state.activeIndex = -1; return; }
    state.activeIndex = ((index % state.entries.length) + state.entries.length) % state.entries.length;
    input.setAttribute("aria-activedescendant", "palette-result-" + state.activeIndex);
    const buttons = list.querySelectorAll?.(".palette-option") || [];
    buttons.forEach((btn, i) => {
      const active = i === state.activeIndex;
      btn.classList?.toggle?.("is-active", active);
      btn.setAttribute?.("aria-selected", String(active));
      if (active) btn.scrollIntoView?.({block: "nearest"});
    });
  }

  function execute(entry) {
    if (!entry) return;
    close(false);
    entry.run();
  }

  function display(items, message = "", requireChoice = false) {
    state.entries = items;
    state.activeIndex = renderPaletteEntries(node, list, status, items, message, setActive, execute, requireChoice);
    if (state.activeIndex < 0) input.removeAttribute("aria-activedescendant");
    else input.setAttribute("aria-activedescendant", "palette-result-" + state.activeIndex);
  }

  async function runQuery(raw) {
    state.pending?.abort();
    const q = String(raw || "").trim();
    const seq = ++state.searchSeq;
    const matchedCmds = filterQuickCommands(commands, q).map(cmd => ({
      title: cmd.title,
      badge: cmd.group,
      group: q ? uiText("Команды и разделы") : cmd.group,
      run: cmd.run
    }));
    if (!q) { display(matchedCmds, ""); return; }
    if (q.length < 2) {
      display(matchedCmds, matchedCmds.length ? "" : uiText("Введите хотя бы 2 символа для поиска по записям."));
      return;
    }
    status.textContent = uiText("Ищем по хранилищу…");
    const pending = state.pending = new AbortController();
    try {
      const response = await api("search?" + new URLSearchParams({q, limit: "12", cards: "1"}), undefined, undefined, pending.signal);
      if (seq !== state.searchSeq || !dialog.open) return;
      const cards = cardMatches(response.cards || [], q, go);
      const exactCommand = matchedCmds.find(cmd => catalogSearchText(cmd.title) === catalogSearchText(q));
      const suggestions = matchedCmds.filter(cmd => cmd !== exactCommand).slice(0, 4);
      const combined = [...cards.entries, ...mapSearchHits(response.items, go), ...suggestions];
      if (exactCommand) combined.unshift(exactCommand);
      const message = cards.requireChoice ? uiText("Выберите карточку по названию и направлению.")
        : combined.length ? "" : uiText("Ничего не найдено по запросу «") + q + uiText("».");
      display(combined, message, cards.requireChoice);
    } catch (error) {
      if (seq !== state.searchSeq || pending.signal.aborted) return;
      display(matchedCmds, error?.message || uiText("Не удалось выполнить поиск."));
    } finally {
      if (state.pending === pending) state.pending = null;
    }
  }

  function hasOtherOpenDialog() {
    const openDialogs = doc?.querySelectorAll?.("dialog[open]");
    if (openDialogs) {
      for (const el of openDialogs) {
        if (el !== dialog) return true;
      }
      return false;
    }
    const openOne = doc?.querySelector?.("dialog[open]");
    return Boolean(openOne && openOne !== dialog);
  }

  function syncTrigger() {
    const blocked = Boolean(editorDialogOpen() || hasOtherOpenDialog());
    trigger.disabled = blocked;
    if (blocked) trigger.setAttribute("aria-disabled", "true");
    else trigger.removeAttribute("aria-disabled");
    return blocked;
  }

  function open() {
    if (dialog.open) return;
    if (syncTrigger()) {
      showToast(uiText("Редактор уже открыт."), {doc});
      return;
    }
    state.returnFocus = doc?.activeElement || trigger;
    input.value = "";
    input.setAttribute("aria-expanded", "true");
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.open = true;
    runQuery("");
    input.focus?.({preventScroll: true});
  }

  function close(restoreFocus = true) {
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    state.pending?.abort();
    if (state.timer !== null) { clearTimeout(state.timer); state.timer = null; }
    state.searchSeq += 1;
    if (dialog.open) {
      if (typeof dialog.close === "function") dialog.close();
      else dialog.open = false;
    }
    if (restoreFocus && state.returnFocus?.isConnected) state.returnFocus.focus?.({preventScroll: true});
    state.returnFocus = null;
  }

  const clear = () => display([], uiText("Ищем по хранилищу…"));
  bindPaletteEvents(doc, dialog, input, state, {setActive, execute, runQuery, open, close, clear, syncTrigger});
  syncTrigger();
  return {trigger, dialog, open, close, runQuery, syncTrigger};
}
