import {english, uiText} from "./workspace-language.js";
import { workspaceBack } from "./workspace-navigation.js";
import { intakeViews } from "./intake.js";
import { planningView } from "./gantt.js";
import { catalogSearchText } from "./project-activity.js";
import { activityHelp } from "./activity-help.js";
import { mountRelationMap } from "./relation-map.js";
import { relationMapHelp } from "./relation-map-help.js";
import { documentForm } from "./document-form.js";
import { markdownEditor } from "./markdown-editor.js";
import { editorDialogOpen, leaveEditor } from "./editor-dialog.js";
import { recordDocument, recordSection } from "./record-document.js";
import { projectArchiveControl, projectEvents, projectUpdatesPanel } from "./project-updates.js";
import { mountDirectionStates } from "./direction-states.js";
import { mountInboxActivity } from "./inbox-activity.js";
import { renderOverviewAttention } from "./overview-attention.js";
import { renderOverviewCommands } from "./overview-commands.js";
import { renderOverviewFolders } from "./overview-folders.js";
import { mountCommandPalette } from "./command-palette.js";
import { mountThemeSwitch } from "./theme.js";
import { showToast } from "./toast.js";
import { reportsView } from "./reports.js";
import { showVaultCheck } from "./vault-check.js";

(() => {
  const main = document.getElementById("content");
  const sectionPicker = document.querySelector(".section-picker");
  const navigation = document.getElementById("workspace-nav");
  const closeNavigation = () => sectionPicker.setAttribute("aria-expanded", "false");
  sectionPicker.addEventListener("click", () => {
    const open = sectionPicker.getAttribute("aria-expanded") === "true";
    sectionPicker.setAttribute("aria-expanded", String(!open));
  });
  document.addEventListener("click", event => {
    if (!sectionPicker.contains(event.target)) closeNavigation();
  });
  sectionPicker.parentElement.addEventListener("focusout", event => {
    if (!event.currentTarget.contains(event.relatedTarget)) closeNavigation();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && sectionPicker.getAttribute("aria-expanded") === "true") {
      closeNavigation();
      sectionPicker.focus();
    }
  });
  const updateBack = workspaceBack(document.getElementById("workspace-back"));
  const typeNames = { direction: uiText("Направление"), project: uiText("Проект"), note: uiText("Заметка") };
  const sections = { overview: uiText("Обзор хранилища"), records: uiText("Карточки") };
  const fields = { status: uiText("Статус"), projectStart: uiText("Согласованное начало"), due: uiText("Срок"), nextStep: uiText("Следующий шаг") };
  let data, byId, directions, pageVersion = 0;

  function node(tag, className = "", text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function link(text, href, className = "") {
    const a = node("a", className, text);
    a.href = href;
    return a;
  }

  function button(text, className, action) {
    const control = node("button", className, text);
    control.type = "button";
    control.addEventListener("click", action);
    return control;
  }

  function option(value, text) {
    const o = node("option", "", text);
    o.value = value;
    return o;
  }

  function section(title, className = "work-panel") {
    const box = node("section", className);
    box.append(node("h2", "work-heading", title));
    return box;
  }

  function labelled(caption, input, className = "work-field") {
    const label = node("label", className);
    label.append(node("span", "", caption), input);
    return label;
  }

  function notice(text) {
    const p = node("p", "field-error", text);
    p.setAttribute("role", "alert");
    return p;
  }

  function go(hash) {
    if (location.hash === hash) render();
    else location.hash = hash;
  }

  function recordURL(id, params) {
    return "#record/" + encodeURIComponent(id) + (params ? "?" + new URLSearchParams(params) : "");
  }

  async function api(path, payload, vaultBinding) {
    let response;
    try {
      const file = payload instanceof Blob;
      const headers = {"X-Brain-Language": document.documentElement.lang || "ru"};
      if (vaultBinding) headers["X-Brain-Vault"] = vaultBinding;
      response = await fetch("/api/" + path, payload === undefined ? {cache: "no-store", headers} : {
        method: "POST", headers: {...headers, "Content-Type": file ? "application/octet-stream" : "application/json"},
        body: file ? payload : JSON.stringify(payload)
      });
    } catch {
      throw new Error(uiText("Не удалось связаться с локальным сервером."));
    }
    const result = await response.json();
    if (!response.ok) {
      const error = new Error(result.error || uiText("Не удалось выполнить запрос."));
      error.status = response.status;
      throw error;
    }
    return result;
  }

  function counted(number, forms) {
    if (english) return number + " " + forms[number === 1 ? 0 : 2];
    const n = number % 100;
    const form = n >= 11 && n <= 19 ? 2 : n % 10 === 1 ? 0 : n % 10 >= 2 && n % 10 <= 4 ? 1 : 2;
    return number + " " + forms[form];
  }

  function scopeName(record) {
    if (!record.direction) return uiText("Без направления");
    return byId.get(record.direction)?.title || uiText("Направление не найдено");
  }

  function pageHead(caption, title, ...actions) {
    const header = node("header", "work-head");
    const copy = node("div");
    copy.append(node("p", "work-vault", caption), node("h1", "work-title", title));
    const toolbar = node("div", "work-tools");
    toolbar.append(...actions);
    header.append(copy, toolbar);
    return header;
  }

  function newRecordURL(kind = "note", direction = "") {
    return "#new/" + kind + (direction ? "?" + new URLSearchParams({direction}) : "");
  }
  function newLink(kind, direction) {
    return link(uiText("Создать карточку"), newRecordURL(kind, direction), "button button-primary");
  }

  const intake = intakeViews({node, link, button, option, section, labelled, notice, api, go, counted, pageHead, recordURL});
  const planning = planningView({node, link, button, option, labelled, notice, api, go, counted, pageHead});
  const reports = reportsView({node, link, button, option, labelled, notice, api, go, counted, pageHead, refreshAfterEdit});

  const utilities = document.querySelector(".masthead-utilities");
  const themeControl = utilities ? mountThemeSwitch(utilities, {node, button}) : null;
  if (utilities) {
    mountCommandPalette(utilities, {
      node, button, api, go,
      onToggleTheme: () => {
        if (!themeControl) return;
        themeControl.toggle();
      }
    });
  }

  async function refreshAfterEdit(saved) {
    const current = location.hash;
    await render();
    if (current !== location.hash) return;
    const message = [uiText("Изменения сохранены."), ...(saved?.projectUpdates?.warnings || [])].join(" ");
    showToast(message, {kind: "ok"});
    const trigger = main.querySelector("[data-edit-document]");
    if (!trigger) return;
    const status = node("span", "report-status");
    status.setAttribute("role", "status");
    trigger.after(status);
    status.textContent = message;
    trigger.focus({preventScroll:true});
  }

  function fieldValue(record, key) {
    const value = record[key];
    if (!value) return node("span", "unknown-value", key === "projectStart" ? uiText("Не указано") : key === "nextStep" ? uiText("Не задан") : uiText("Не указан"));
    if (!record.fieldSources?.[key]) return node("span", "", value);
    const a = link(value, recordURL(record.id, {field: key}), "field-source");
    a.title = record.fieldSources[key].path + uiText(" · строка ") + record.fieldSources[key].line;
    return a;
  }

  function showCatalogWarnings() {
    for (const warning of data.warnings || []) main.append(notice(warning));
    if (data.warningTotal > (data.warnings?.length || 0))
      main.append(link(uiText("Все замечания к карточкам"), "#check"));
  }

  async function overview() {
    main.append(pageHead(data.name, sections.overview, link(uiText("Проверить хранилище"), "#check", "button button-secondary"),
      button(uiText("Обновить обзор"), "button button-secondary", render), newLink()));
    showCatalogWarnings();
    const stats = node("nav", "work-stats");
    stats.setAttribute("aria-label", uiText("Состав хранилища"));
    for (const [type, caption] of [["direction",uiText("Направления")],["project",uiText("Проекты")],["note",uiText("Заметки")],["person",uiText("Люди")]]) {
      const href = type === "person" ? "#people" : "#records?type=" + type;
      const count = type === "person" ? data.peopleCount : data.records.filter(r => r.type === type).length;
      const metric = link("", href, "work-stat");
      metric.append(node("span", "metric-name", caption), node("strong", "metric-count", count));
      stats.append(metric);
    }

    const layout = node("div", "overview-layout");
    const primary = node("div", "overview-primary");
    const arrivals = section(uiText("Последние входящие"), "work-panel inbox-activity");
    const states = node("details", "work-panel overview-states");
    const stateSummary = node("summary", "work-heading", uiText("Состояние направлений"));
    stateSummary.append(node("span", "overview-total", directions.length));
    states.append(stateSummary);
    states.addEventListener("toggle", () => {
      if (states.open && states.childElementCount === 1) {
        mountDirectionStates(states, {node, link, button, notice, api, recordURL, counted});
      }
    });
    const sidebar = node("div", "overview-sidebar");
    const commandsFold = node("details", "work-panel overview-commands-fold");
    commandsFold.append(node("summary", "", uiText("Запросы для чата")), renderOverviewCommands({node, button}, data.root));
    sidebar.append(renderOverviewAttention({node, link}, api), renderOverviewFolders({node, counted}, data.folders), commandsFold);
    primary.append(arrivals, states);
    layout.append(primary, sidebar);
    main.append(stats, layout);
    await mountInboxActivity(arrivals, {node, link, button, option, notice, api});
  }

  function recordRow(record) {
    const a = link("", recordURL(record.id), "record-row");
    const label = node("div", "record-main");
    label.append(node("span", "row-title", record.title), node("span", "record-path", record.path));
    a.append(node("span", "type-icon type-" + record.type, typeNames[record.type]?.slice(0,1) || "•"), label,
      node("span", "record-side", record.type === "direction" ? typeNames.direction : scopeName(record)));
    return a;
  }

  function recordsPage(params) {
    const create = newLink();
    main.append(pageHead(data.name, sections.records, create));
    showCatalogWarnings();
    const sectionNode = node("section", "work-panel");
    const filters = node("div", "filter-row");
    const keyword = node("input");
    keyword.type = "search";
    keyword.placeholder = uiText("Название или другое имя");
    keyword.value = params.get("q") || "";
    const type = node("select"), area = node("select");
    type.append(option("", uiText("Все типы")), ...Object.entries(typeNames).map(([k,v]) => option(k,v)));
    type.value = params.get("type") || "";
    area.append(option("", uiText("Все направления")), option("none", uiText("Без направления")), ...directions.map(d => option(d.id,d.title)));
    area.value = params.get("direction") || "";
    filters.append(labelled(uiText("Найти карточку"), keyword), labelled(uiText("Тип"), type), labelled(uiText("Направление"), area));
    const list = node("div", "record-list");
    function filter() {
      create.href = newRecordURL(type.value || "note", type.value === "direction" || area.value === "none" ? "" : area.value);
      const term = catalogSearchText(keyword.value.trim());
      const matches = data.records.filter(r => (!type.value || r.type === type.value) &&
        (!area.value || (area.value === "none" ? !r.direction && r.type !== "direction" : r.direction === area.value || r.id === area.value)) &&
        [r.title, ...(r.aliases || [])].some(t => catalogSearchText(t).includes(term)));
      list.replaceChildren(...matches.map(recordRow));
      if (!matches.length) list.append(node("p", "muted", data.records.length ? uiText("По этому фильтру карточек не найдено.") : uiText("В хранилище пока нет карточек.")));
    }
    function applyFilters() {
      const query = new URLSearchParams();
      for (const [key, field] of [["type", type], ["direction", area], ["q", keyword]]) {
        if (field.value) query.set(key, field.value);
      }
      history.replaceState(history.state, "", "#records" + (query.size ? "?" + query : ""));
      filter();
    }
    [type, area].forEach(control => control.addEventListener("change", applyFilters));
    keyword.addEventListener("input", applyFilters);
    filter();
    sectionNode.append(filters, list);
    main.append(sectionNode);
  }

  function recordFacts(record) {
    const facts = node("dl", "record-facts");
    for (const [key, caption] of Object.entries(fields)) {
      const wrap = node("div");
      const dd = node("dd");
      dd.append(fieldValue(record, key));
      wrap.append(node("dt", "", caption), dd);
      facts.append(wrap);
    }
    return facts;
  }

  async function recordPage(recordId, params, version, openEditor = false) {
    const selector = recordId ? {id:recordId} : {path:params.get("path"), short:params.get("short") || ""};
    const full = params.get("view") === "full" || params.get("source") === "1" ||
      ["line", "field", "section", "revision"].some(key => params.has(key));
    if (!full) selector.view = "current";
    if (recordId && params.has("revision") && /^[1-9]\d*$/.test(params.get("line") || "")) {
      selector.revision = params.get("revision");
      selector.line = params.get("line");
    }
    const record = await api("record?" + new URLSearchParams(selector));
    const id = record.id;
    if (version !== pageVersion) return;
    const destination = {person:"#person/", plan:"#plan/", report_issue:"#reports/issue?id=", weekly_review:"#reports/issue?id="}[record.type];
    if (destination) {
      history.replaceState(history.state, "", destination + encodeURIComponent(id));
      return render();
    }
    const actions = [];
    const edit = button(uiText("Редактировать"), "button button-secondary", () => openCardEditor());
    edit.dataset.editDocument = "";
    async function openCardEditor() {
      if (edit.disabled || editorDialogOpen()) return;
      edit.disabled = true;
      try { await editPage(id, null, params, version, edit); }
      catch (error) { if (edit.isConnected) edit.after(notice(error.message)); }
      finally { edit.disabled = false; }
    }
    if (record.root && record.path) {
      const obsidianHref = "obsidian://open?path=" + encodeURIComponent(record.root + "/" + record.path);
      const obsidianLink = link(uiText("Открыть в Obsidian ↗"), obsidianHref, "button button-secondary obsidian-open-link");
      obsidianLink.title = record.path;
      actions.push(obsidianLink);
    }
    if (record.type !== "markdown") actions.push(link(uiText("Показать связи"), "#map?" + new URLSearchParams({id}), "text-link"), edit);
    if (record.type === "markdown" && record.project_id) actions.push(link(uiText("К проекту"), recordURL(record.project_id), "text-link"));
    else if (record.type === "markdown" && record.direction) actions.push(link(uiText("К направлению"), recordURL(record.direction), "text-link"));
    if (record.type === "project") actions.unshift(link(uiText("Гант проекта"), "#project-gantt/" + encodeURIComponent(id), "button button-primary"));
    const header = pageHead((typeNames[record.type] || "Markdown") + " · " + record.vaultName, record.title, ...actions);
    header.classList.add("record-head");
    main.replaceChildren(header);
    const panel = node("section","work-panel record-panel");
    const meta = node("div", "record-meta");
    panel.append(meta);
    const areaLine = node("p", "muted");
    if (record.type !== "direction" && record.type !== "markdown") {
      areaLine.textContent = record.direction ? uiText("Направление · ") : uiText("Без направления");
      meta.append(areaLine);
    }
    if (record.aliases?.length) meta.append(node("p","muted",uiText("Другие названия · ") + record.aliases.join(", ")));
    const isStream = record.type === "project" || record.type === "direction";
    if (isStream) {
      meta.append(full
        ? link(record.type === "direction" ? uiText("К рабочему столу") : uiText("К сводке проекта"), recordURL(id), "text-link")
        : link(uiText("Полный текст и история"), recordURL(id, {view:"full"}), "text-link"));
      const ui = {node, button, link, notice, api, labelled, counted};
      if (!full) {
        panel.append(projectUpdatesPanel(ui, record, () => go(recordURL(id))));
      } else {
        for (const warning of record.projectUpdates.warnings || []) panel.append(notice(warning));
        const history = node("details", "project-full-history");
        history.append(node("summary", "text-link", uiText("Хронология событий · ") + record.projectUpdates.total),
          projectEvents(ui, record, true));
        panel.append(history, projectArchiveControl(ui, record, render));
      }
      if (record.type === "project") {
        panel.append(recordFacts(record));
      } else if (record.nextStep) {
        const facts = node("dl", "record-facts");
        const wrap = node("div");
        const dd = node("dd");
        dd.append(fieldValue(record, "nextStep"));
        wrap.append(node("dt", "", fields.nextStep), dd);
        facts.append(wrap);
        panel.append(facts);
      }
    }
    main.append(panel);
    if (!isStream || full) {
      showRecordText(record, params, panel, meta);
    }
    if (openEditor && edit.isConnected) await openCardEditor();
    if (!record.direction && record.type !== "direction") return;
    const mapURL = "#map?" + new URLSearchParams({id});
    if (record.type !== "direction") {
      const area = link(uiText("Открыть направление"), recordURL(record.direction), "text-link");
      areaLine.append(area);
      const context = await api("workspace/context?directions=1").catch(() => null);
      if (version !== pageVersion || !context) return;
      const direction = context.directions.find(item => item.id === record.direction);
      if (direction) area.textContent = direction.title;
      else area.replaceWith(uiText("Направление не найдено"));
      return;
    }
    const related = section(uiText("Связанные карточки"));
    const shortcuts = node("div", "work-tools");
    shortcuts.append(newLink("project", id), link(uiText("Люди направления"), "#people?" + new URLSearchParams({direction:id}), "text-link"));
    related.append(shortcuts);
    main.append(related);
    const context = await api("map?" + new URLSearchParams({action:"focus", id})).catch(() => null);
    if (version !== pageVersion) return;
    if (!context) { related.prepend(link(uiText("Открыть карту связей"), mapURL, "text-link")); return; }
    const links = node("div", "record-list");
    for (const group of context.groups) {
      for (const child of group.items) {
        if (!child.missing && (child.type === "project" || child.type === "note")) {
          links.append(link(child.title, recordURL(child.id), "record-row text-link"));
        }
      }
    }
    const count = context.groups.reduce((sum, group) => sum + group.total, 0);
    if (count > links.childElementCount) links.append(link(uiText("Все связи · ") + count, mapURL, "record-row text-link"));
    if (!count) links.append(node("p", "muted", uiText("Связанных карточек пока нет.")));
    shortcuts.before(links);
  }

  function showRecordText(record, params, panel, meta) {
    const selectedField = params.get("field");
    const requestedLine = record.resolvedLine || Number(params.get("line"));
    const outdated = !record.resolvedLine && params.has("revision") && params.get("revision") !== record.revision;
    const selectedLine = record.fieldSources?.[selectedField]?.line ||
      (!outdated && Number.isSafeInteger(requestedLine) && requestedLine > 0 && requestedLine <= record.raw.split(/\r?\n/).length
        ? requestedLine : null);
    if (outdated) panel.append(notice(uiText("Карточка изменилась после открытия обзора. Сверьте новую версию.")),
      link(uiText("Вернуться к обзору"), "#overview", "text-link"));
    if (selectedField && !selectedLine) panel.append(node("p","muted",uiText("Поле сейчас не задано.")));
    const sourceBox = node("details","record-source");
    sourceBox.open = Boolean(selectedLine) || params.get("source") === "1";
    const sourceSummary = node("summary", "text-link", uiText("Исходник") + (selectedLine ? uiText(" · строка ") + selectedLine : ""));
    sourceSummary.title = record.path;
    sourceBox.append(sourceSummary, node("p", "record-path", record.path));
    const lines = node("div", "source-lines");
    lines.tabIndex = 0;
    lines.setAttribute("role", "region");
    lines.setAttribute("aria-label", uiText("Строки файла ") + record.path);
    function showSource() {
      if (!sourceBox.open || lines.childElementCount) return;
      record.raw.split(/\r?\n/).forEach((line,index) => {
        const n = index + 1;
        const row = node("div","source-line" + (n === selectedLine ? " highlight" : ""));
        if (n === selectedLine) row.setAttribute("aria-current", "true");
        row.append(node("span","line-number",n),node("code","line-text",line || " "));
        lines.append(row);
      });
    }
    showSource();
    sourceBox.addEventListener("toggle", showSource);
    sourceBox.append(lines);
    meta.append(sourceBox);
    if (record.body?.trim()) {
      const body = recordDocument(record, record.body, {link}, {omitTitle:record.title});
      body.hidden = sourceBox.open;
      sourceBox.addEventListener("toggle", () => { body.hidden = sourceBox.open; });
      panel.append(body);
    }
    if (!record.body && !record.aliases?.length && record.type !== "project") panel.append(node("p","muted",uiText("Текст карточки пока пуст.")));
    if (selectedLine) {
      const highlight = lines.querySelector(".highlight");
      if (highlight) lines.scrollTop = highlight.offsetTop - (lines.clientHeight - highlight.offsetHeight) / 2;
    } else if (params.get("section")) {
      const heading = recordSection(main, params.get("section"));
      if (heading) heading.scrollIntoView({block:"start"});
      else meta.append(node("p", "muted", uiText("Раздел «") + params.get("section") + uiText("» не найден.")));
    }
  }

  async function editPage(id, kind, params, version, trigger) {
    const read = () => api("record?" + new URLSearchParams({id}));
    const [context, record] = await Promise.all([api("workspace/context?directions=1"), id ? read() : null]);
    if (version !== pageVersion || (trigger && !trigger.isConnected)) return;
    const form = node("form","work-panel work-editor");
    const properties = node("div", "editor-property-fields");
    if (record) {
      const details = node("details", "editor-properties");
      details.append(node("summary", "", uiText("Свойства карточки")), properties);
      form.append(details);
      properties.addEventListener("invalid", () => { details.open = true; }, true);
    } else {
      main.replaceChildren(pageHead(context.name, uiText("Новая карточка")), form);
      form.append(properties);
    }
    const type = node("select");
    for (const [k,v] of Object.entries(typeNames)) type.append(option(k,v));
    type.value = record?.type || kind || "note";
    if (!type.value) type.value = "note";
    type.disabled = Boolean(id);
    properties.append(labelled(uiText("Тип карточки"), type));
    const controls = {};
    function input(key, caption, tag = "input", parent = properties) {
      const field = node(tag);
      field.name = key;
      controls[key] = field;
      parent.append(labelled(caption, field));
      return field;
    }
    const title = input("title", uiText("Название"));
    title.required = true;
    const area = input("direction", uiText("Направление"), "select");
    area.append(option("", uiText("Без направления")), ...context.directions.map(r => option(r.id,r.title)));
    const initialDir = record ? record.direction : params.get("direction");
    if (initialDir && !context.directions.some(r => r.id === initialDir)) area.append(option(initialDir, uiText("Направление не найдено · ") + initialDir));
    const aliases = input("aliases", uiText("Другие названия (по одному в строке)"), "textarea");
    aliases.rows = 2;
    const meta = node("div", "editor-metadata");
    for (const [key,caption] of Object.entries(fields)) {
      const field = input(key, caption, "input", meta);
      if (key === "projectStart") field.type = "date";
    }
    properties.append(meta);
    function syncType() {
      const isDir = type.value === "direction";
      const isProj = type.value === "project";
      area.parentElement.hidden = isDir;
      meta.hidden = !isProj && !isDir;
      for (const key of Object.keys(fields)) {
        controls[key].parentElement.hidden = isDir && key !== "nextStep";
      }
    }
    type.addEventListener("change",syncType);
    syncType();
    const body = node("textarea");
    body.name = "body";
    controls.body = body;
    form.append(markdownEditor({node, button}, body, {label:uiText("Текст карточки"), render:text =>
      recordDocument(record || {}, text, {link})}));
    function valuesOf(item) {
      return Object.fromEntries(Object.keys(controls).map(key => {
        const value = key === "aliases" ? item.aliases?.join("\n") : item[key];
        return [key, String(value ?? "").replace(/\r\n?/g, "\n")];
      }));
    }
    const initial = valuesOf(record || {direction:initialDir});
    for (const [key, field] of Object.entries(controls)) field.value = initial[key];
    let requestId = crypto.randomUUID(), sentSignature;
    documentForm({node, button, notice}, {form, fields:controls, original:record, valuesOf,
      read:record && read,
      dialog:record && {title:uiText("Редактировать карточку"), context:record.title, initialFocus:body, trigger},
      cancel:!record && link(uiText("Отменить"), "#records", "button button-secondary"),
      save(values, baseline, revision) {
        const payload = {title:values.title.trim(), body:values.body, aliases:values.aliases.split("\n").map(v => v.trim()).filter(Boolean),
          direction:type.value === "direction" ? null : values.direction || null};
        if (type.value === "project") for (const key of Object.keys(fields)) payload[key] = values[key].trim() || null;
        else if (type.value === "direction") payload.nextStep = values.nextStep.trim() || null;
        if (record) {
          for (const key of Object.keys(payload)) if (values[key] === baseline[key]) delete payload[key];
          return api("records/edit", {...payload, id, revision});
        }
        payload.type = type.value;
        const signature = JSON.stringify(payload);
        if (sentSignature && sentSignature !== signature) requestId = crypto.randomUUID();
        sentSignature = signature;
        return api("records/create", {...payload, requestId});
      },
      onSaved:saved => record ? refreshAfterEdit(saved) : go(recordURL(saved.id))
    });
  }

  async function render() {
    const version = ++pageVersion;
    if (/^#plans(?:$|\?)/.test(location.hash)) {
      const filters = new URLSearchParams(location.hash.split("?")[1]);
      if (!filters.has("view")) filters.set("view", "plans");
      history.replaceState(history.state, "", "#activity?" + filters);
    }
    if (location.hash.split("?")[0] === "#ask") history.replaceState(history.state, "", "#overview");
    const raw = location.hash.slice(1) || "overview";
    const split = raw.indexOf("?");
    const route = split < 0 ? raw : raw.slice(0,split);
    const params = new URLSearchParams(split < 0 ? "" : raw.slice(split + 1));
    const [page, recordId] = route.split("/");
    updateBack();
    const isPlan = ["activity", "activity-help", "okr", "project-gantt", "offplan-gantt", "plan"].includes(page);
    document.body.classList.toggle("gantt-screen", (Boolean(recordId) && (page === "plan" || page === "project-gantt")) || page === "offplan-gantt");
    const nav = page === "check" ? "overview" : page === "map-help" ? "map" : isPlan ? "activity" : page === "person" ? "people" : ["new","edit","record"].includes(page) ? "records" : page;
    closeNavigation();
    const navLinks = navigation.querySelectorAll("[data-page]");
    const currentLink = Array.from(navLinks).find(a => a.dataset.page === nav) || navLinks[0];
    for (const a of navLinks) {
      if (a === currentLink) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    }
    sectionPicker.querySelector(".section-name").textContent = currentLink.textContent;
    main.classList.toggle("planning-main", isPlan);
    main.setAttribute("aria-busy","true");
    try {
      if (page === "check") {
        const view = node("div");
        main.replaceChildren(view);
        await showVaultCheck(view, params, {node, link, button, section, api, pageHead, counted,
          openSource: null, rerun: () => go("#check"),
          pin: url => { if (version === pageVersion && location.hash === "#" + raw) history.replaceState(history.state, "", url); }});
      } else if (page === "reports") {
        const view = node("div", "reports-view");
        main.replaceChildren(view);
        await reports(view, recordId || "issues", params);
      } else if (page === "map-help") {
        main.replaceChildren(relationMapHelp(params));
      } else if (page === "map") {
        const view = node("div", "relation-map");
        main.replaceChildren(view);
        await mountRelationMap(view, {api, params, node, link, button, pageHead, counted});
      } else if (page === "activity-help") {
        main.replaceChildren(activityHelp(params));
      } else if (page === "record" && (recordId || params.has("path"))) {
        main.replaceChildren();
        await recordPage(decodeURIComponent(recordId || ""), params, version);
      } else if (page === "edit" && recordId) {
        const id = decodeURIComponent(recordId);
        history.replaceState(history.state, "", recordURL(id));
        await recordPage(id, params, version, true);
      } else if (page === "new") {
        await editPage(null, recordId, params, version);
      } else if (isPlan) {
        const view = node("div", "planning-view");
        main.replaceChildren(view);
        await planning(view, recordId && decodeURIComponent(recordId), params.get("task"), page);
      } else if (["inbox", "people", "person"].includes(page)) {
        const withDirections = page === "person" || (page === "inbox" && params.has("path"))
          || (page === "people" && params.has("direction") && !params.has("team"));
        const context = page === "inbox" && !withDirections
          ? await api("planning-vault")
          : await api("workspace/context" + (withDirections ? "?directions=1" : ""));
        if (version !== pageVersion) return;
        const view = node("div", "intake-view");
        main.replaceChildren(view);
        await intake[page](view, {params, id: decodeURIComponent(recordId || ""), vault: context.name, binding: context.binding,
          directions: context.directions || []});
      } else {
        const loaded = await api("workspace");
        if (version !== pageVersion) return;
        data = loaded;
        byId = new Map(data.records.map(r => [r.id,r]));
        directions = data.records.filter(r => r.type === "direction");
        main.replaceChildren();
        if (page === "records") recordsPage(params);
        else await overview();
      }
      if (version !== pageVersion) return;
      document.title = (main.querySelector("h1")?.textContent || uiText("Хранилище")) + uiText(" · Второй мозг");
    } catch (error) {
      if (version === pageVersion) {
        main.replaceChildren(notice(error.message),button(uiText("Повторить"), "button button-secondary", render));
        if (page !== "check") main.append(link(uiText("Проверить хранилище"), "#check", "button button-secondary"));
      }
    } finally {
      if (version === pageVersion) main.removeAttribute("aria-busy");
    }
  }
  document.querySelector(".skip-link").addEventListener("click",event => { event.preventDefault(); main.focus(); });
  const scrollPositions = new WeakMap();
  window.navigation?.addEventListener("navigate", event => {
    const current = window.navigation.currentEntry;
    if (current && event.hashChange) scrollPositions.set(current, window.scrollY);
    if (!editorDialogOpen() || !event.hashChange || !event.cancelable) return;
    event.preventDefault();
    const destination = event.destination;
    leaveEditor(() => {
      if (event.navigationType === "traverse") window.navigation.traverseTo(destination.key);
      else window.navigation.navigate(destination.url, {history:event.navigationType === "replace" ? "replace" : "push"});
    });
  });
  window.addEventListener("hashchange", event => {
    const navigate = async () => {
      const entry = window.navigation?.currentEntry;
      main.focus({preventScroll:true});
      window.scrollTo(0,0);
      await render();
      if (entry && entry === window.navigation.currentEntry && scrollPositions.has(entry)) {
        window.scrollTo(0, scrollPositions.get(entry));
      }
    };
    if (!editorDialogOpen()) { navigate(); return; }
    // Older browsers deliver Back only after committing it. Restore the draft
    // above the destination so continuing the edit preserves a working Back link.
    history.pushState(null, "", event.oldURL);
    leaveEditor(() => history.back());
  });
  render();
})();
