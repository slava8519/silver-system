import {uiText} from "../shared/i18n.js";
import {editorDialogOpen} from "../shared/editor-dialog.js";

const TYPE_LABELS = () => ({
  direction: uiText("Направление"),
  project: uiText("Проект"),
  note: uiText("Заметка"),
  task: uiText("Задача"),
  plan: uiText("План"),
  person: uiText("Человек"),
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
  const kindLabel = labels[item.type] || item.type || "Markdown";
  const line = Number.isSafeInteger(item.start) && item.start > 0 ? item.start : null;
  if (item.type === "person" && item.id) {
    return {href: "#person/" + encodeURIComponent(item.id), external: false, kindLabel};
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
    const query = new URLSearchParams({kind: "task"});
    if (line) query.set("line", String(line));
    return {href: "/source/" + encodeURIComponent(item.id) + "?" + query, external: true, kindLabel};
  }
  if ((item.type === "direction" || item.type === "project" || item.type === "note") && item.id) {
    const query = line ? "?" + new URLSearchParams({line: String(line)}) : "";
    return {href: "#record/" + encodeURIComponent(item.id) + query, external: false, kindLabel};
  }
  if (item.type === "inbox" && item.path) {
    return {href: "#inbox?" + new URLSearchParams({path: item.path}), external: false, kindLabel};
  }
  if (item.type === "original" && item.path) {
    const match = /^Sources\/Originals\/([a-f0-9]{64})\.(?:md|txt)$/i.exec(item.path);
    if (match) {
      return {href: "/original/" + match[1] + (line ? "?start=" + line : ""), external: true, kindLabel};
    }
  }
  if (item.path) {
    const query = new URLSearchParams({path: item.path});
    if (line) query.set("line", String(line));
    return {href: "#record?" + query, external: false, kindLabel};
  }
  return {href: "#overview", external: false, kindLabel};
}

export function quickCommands({go, onToggleTheme} = {}) {
  const list = [
    {id: "nav-overview", title: uiText("Обзор"), keywords: "overview home главная сводка", group: uiText("Разделы"), run: () => go("#overview")},
    {id: "nav-inbox", title: uiText("Входящие"), keywords: "inbox capture добавить файл текст", group: uiText("Разделы"), run: () => go("#inbox")},
    {id: "nav-activity", title: uiText("Проекты и Гант"), keywords: "gantt plans okr проекты планы гант", group: uiText("Разделы"), run: () => go("#activity")},
    {id: "nav-offplan-gantt", title: uiText("Проекты вне планов"), keywords: "offplan adhoc вне планов вне okr гант спонтанные", group: uiText("Разделы"), run: () => go("#offplan-gantt")},
    {id: "nav-suggestions", title: uiText("Предложения: проекты и КР"), keywords: "suggestions candidates предложения кандидаты проекты кр okr", group: uiText("Разделы"), run: () => go("#offplan-gantt?tab=suggestions")},
    {id: "nav-reports", title: uiText("Отчёты"), keywords: "reports templates series отчёты шаблоны", group: uiText("Разделы"), run: () => go("#reports")},
    {id: "nav-records", title: uiText("Карточки"), keywords: "records cards notes направления заметки карточки", group: uiText("Разделы"), run: () => go("#records")},
    {id: "nav-people", title: uiText("Люди"), keywords: "people teams люди команда", group: uiText("Разделы"), run: () => go("#people")},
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
  const shortcutText = isMac ? "⌘K" : "Ctrl+K";

  const trigger = button("", "palette-trigger", () => onOpen());
  trigger.dataset.control = "command-palette";
  trigger.setAttribute("aria-label", uiText("Быстрый поиск (") + shortcutText + ")");
  trigger.title = uiText("Быстрый поиск (") + shortcutText + ")";
  trigger.append(
    node("span", "palette-trigger-icon", "⌕"),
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
  head.append(node("span", "palette-search-icon", "⌕"), input, closeBtn);

  const list = node("div", "palette-results");
  list.setAttribute("role", "listbox");
  const status = node("p", "palette-status");
  status.setAttribute("role", "status");
  const foot = node("div", "palette-foot");
  foot.append(node("span", "", uiText("↑↓ выбор · Enter открыть · Esc закрыть")));
  shell.append(head, list, status, foot);
  dialog.append(shell);
  doc?.body?.append?.(dialog);
  return {doc, trigger, dialog, input, list, status};
}

function renderPaletteEntries(node, list, status, items, message, onHover, onExecute) {
  list.replaceChildren();
  status.textContent = message;
  if (!items.length) return -1;
  let lastGroup = "";
  items.forEach((entry, index) => {
    if (entry.group && entry.group !== lastGroup) {
      lastGroup = entry.group;
      list.append(node("div", "palette-group-title", entry.group));
    }
    const option = node("button", "palette-option");
    option.type = "button";
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", String(index === 0));
    if (index === 0) option.classList.add("is-active");
    const main = node("div", "palette-option-main");
    const titleRow = node("div", "palette-option-top");
    titleRow.append(node("span", "palette-option-title", entry.title));
    if (entry.badge) titleRow.append(node("span", "palette-badge", entry.badge));
    main.append(titleRow);
    if (entry.meta) main.append(node("div", "palette-option-meta", entry.meta));
    if (entry.snippet) main.append(node("div", "palette-option-snippet", entry.snippet));
    option.append(main);
    option.addEventListener("mouseenter", () => onHover(index));
    option.addEventListener("click", () => onExecute(entry));
    list.append(option);
  });
  return 0;
}

function mapSearchHits(items, go) {
  return (items || []).map(item => {
    const route = searchResultRoute(item);
    const locationText = [item.path, item.start ? uiText("строка ") + item.start : ""].filter(Boolean).join(" · ");
    return {
      title: item.title || item.path || uiText("Без названия"),
      badge: route.kindLabel,
      meta: item.planTitle ? item.planTitle + " · " + locationText : locationText,
      snippet: item.text || "",
      group: uiText("Записи хранилища"),
      run: () => {
        if (route.external) globalThis.window?.open?.(route.href, "_blank", "noopener");
        else go(route.href);
      }
    };
  });
}

function bindPaletteEvents(doc, dialog, input, state, actions) {
  input.addEventListener("input", () => {
    if (state.timer !== null) clearTimeout(state.timer);
    const value = input.value;
    if (!value.trim()) { actions.runQuery(""); return; }
    state.timer = setTimeout(() => { state.timer = null; actions.runQuery(value); }, 130);
  });
  dialog.addEventListener("keydown", event => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      actions.setActive(state.activeIndex + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      actions.setActive(state.activeIndex - 1);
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
  doc?.addEventListener?.("keydown", event => {
    if (event.defaultPrevented || event.isComposing) return;
    const isK = event.code === "KeyK" || String(event.key || "").toLowerCase() === "k";
    if ((event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && isK) {
      if (dialog.open) { event.preventDefault(); actions.close(true); return; }
      if (editorDialogOpen() || doc?.querySelector?.("dialog[open]") || event.target?.closest?.(".markdown-editor")) return;
      event.preventDefault();
      actions.open();
    }
  });
}

export function mountCommandPalette(container, ui) {
  const {node, button, api, go, onToggleTheme} = ui;
  const commands = quickCommands({go, onToggleTheme});
  const state = {entries: [], activeIndex: 0, searchSeq: 0, timer: null, returnFocus: null};
  const {doc, trigger, dialog, input, list, status} = createPaletteElements(
    container, node, button, () => open(), () => close()
  );

  function setActive(index) {
    if (!state.entries.length) { state.activeIndex = -1; return; }
    state.activeIndex = ((index % state.entries.length) + state.entries.length) % state.entries.length;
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

  function display(items, message = "") {
    state.entries = items;
    state.activeIndex = renderPaletteEntries(node, list, status, items, message, setActive, execute);
  }

  async function runQuery(raw) {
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
    try {
      const response = await api("search?" + new URLSearchParams({q, limit: "12"}));
      if (seq !== state.searchSeq || !dialog.open) return;
      const combined = [...mapSearchHits(response.items, go), ...matchedCmds.slice(0, 4)];
      display(combined, combined.length ? "" : uiText("Ничего не найдено по запросу «") + q + uiText("»."));
    } catch (error) {
      if (seq !== state.searchSeq) return;
      display(matchedCmds, error?.message || uiText("Не удалось выполнить поиск."));
    }
  }

  function open() {
    if (dialog.open || editorDialogOpen() || doc?.querySelector?.("dialog[open]")) return;
    state.returnFocus = doc?.activeElement || trigger;
    input.value = "";
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.open = true;
    runQuery("");
    input.focus?.({preventScroll: true});
  }

  function close(restoreFocus = true) {
    if (state.timer !== null) { clearTimeout(state.timer); state.timer = null; }
    state.searchSeq += 1;
    if (dialog.open) {
      if (typeof dialog.close === "function") dialog.close();
      else dialog.open = false;
    }
    if (restoreFocus && state.returnFocus?.isConnected) state.returnFocus.focus?.({preventScroll: true});
    state.returnFocus = null;
  }

  bindPaletteEvents(doc, dialog, input, state, {setActive, execute, runQuery, open, close});
  return {trigger, dialog, open, close, runQuery};
}
