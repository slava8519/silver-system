import {uiText} from "../shared/i18n.js";
import {button, el, link, node, notice} from "../shared/dom.js";
import {icon} from "../shared/icons.js";
import {obsidianOpenUrl} from "../shared/obsidian.js";
import {glossaryView} from "../shared/api.js";
import {
  buildScopeTitleMap, describeGlossaryError, emptyGlossaryMessage, formatAliasesPreview,
  formatGlossaryDateTime, formatScopeLabel, glossaryCardPath, glossaryOrigins, glossaryStatuses,
  glossaryTabLabels, parseScopeCode, scopeCode,
} from "./glossary-labels.js";
import {buildScopeSelect, openGlossaryEditor, openGlossaryLookupModal} from "./glossary-editor.js";

function initGlossaryFilter(params) {
  const get = k => (typeof params?.get === "function" ? params.get(k) : params?.[k]) || "";
  const rawStatus = get("status");
  const status = Object.hasOwn(glossaryTabLabels, rawStatus) ? rawStatus : "active";
  const rawScope = get("scope");
  const rawScopeId = get("scopeId");
  const initialScope = rawScope && rawScope !== "all" ? scopeCode(rawScope, rawScopeId) : "";
  const offsetRaw = Number(get("offset"));
  return {
    query: get("query"),
    status,
    scopeCode: initialScope,
    offset: Number.isInteger(offsetRaw) && offsetRaw >= 0 ? offsetRaw : 0,
    limit: 25,
  };
}

function buildToggleSwitch(ctx, key, title, checked, disabled = false) {
  const next = {enabled: Boolean(ctx.enabled), proposals: Boolean(ctx.proposals), [key]: !ctx[key]};
  const toggle = button("", "pref-switch", () => openGlossaryEditor(ctx, "configure", next));
  toggle.dataset.glMode = key;
  toggle.setAttribute("role", "switch");
  toggle.setAttribute("aria-label", title);
  toggle.setAttribute("aria-checked", String(Boolean(checked)));
  toggle.disabled = disabled;
  const label = disabled && checked ? uiText("На паузе") : checked ? uiText("Вкл") : uiText("Выкл");
  toggle.append(node("span", "", label), el("i", {"aria-hidden": "true"}));
  return toggle;
}

function renderAliasesCell(aliases) {
  const td = el("td", {dataset: {label: uiText("Алиасы / ASR")}});
  const {visible, overflow, rest} = formatAliasesPreview(aliases, 4);
  if (!visible.length) {
    td.append(node("span", "muted", "—"));
    return td;
  }
  const wrap = el("div", {className: "gl-chips"});
  for (const alias of visible) wrap.append(node("span", "gl-chip", alias));
  if (overflow > 0) {
    const more = button(`+${uiText("ещё")} ${overflow}`, "gl-chip-more", () => {
      more.replaceWith(...rest.map(alias => node("span", "gl-chip", alias)));
    });
    wrap.append(more);
  }
  td.append(wrap);
  return td;
}

function renderDefinitionCell(ctx, item) {
  const td = el("td", {dataset: {label: uiText("Значение и написание")}});
  const wrap = el("div", {className: "gl-def-wrap"});
  const def = String(item.definition || "");
  if (def.length > 140) {
    let expanded = false;
    const textEl = node("p", "gl-def-text", def.slice(0, 140) + "…");
    const toggle = button(uiText("Показать полностью"), "text-link gl-def-toggle", () => {
      expanded = !expanded;
      textEl.textContent = expanded ? def : def.slice(0, 140) + "…";
      toggle.textContent = expanded ? uiText("Свернуть") : uiText("Показать полностью");
    });
    wrap.append(textEl, toggle);
  } else if (def) {
    wrap.append(node("p", "gl-def-text", def));
  } else {
    wrap.append(node("p", "muted gl-def-text", uiText("Значение пока не заполнено.")));
  }
  if (item.outputForm && item.outputForm !== item.term) {
    wrap.append(node("p", "gl-output-form", `${uiText("В отчётах")}: ${item.outputForm}`));
  }
  if (Array.isArray(item.sources) && item.sources.length) {
    wrap.append(node("p", "gl-sources", `${uiText("Источники")}: ${item.sources.join(", ")}`));
  }
  const filePath = glossaryCardPath(item);
  if (filePath && (ctx.root || ctx.vault)) {
    const href = ctx.root
      ? obsidianOpenUrl({root: ctx.root, path: filePath})
      : obsidianOpenUrl({vault: ctx.vault, file: filePath});
    wrap.append(link(uiText("Открыть в Obsidian"), href, "text-link"));
  }
  td.append(wrap);
  return td;
}

function renderActionsCell(ctx, item) {
  const td = el("td", {className: "gl-row-actions", dataset: {label: uiText("Действия")}});
  const tools = el("div", {className: "work-tools"});
  const targetBlocked = item.targetStatus === "needs_review";
  const add = (label, mode, cls = "button button-secondary", disabled = false) => {
    const btn = button(label, cls, () => openGlossaryEditor(ctx, mode, item));
    btn.dataset.glRowAction = mode;
    btn.disabled = disabled;
    tools.append(btn);
    return btn;
  };
  if (item.status === "needs_review" || item.brokenScope) {
    add(uiText("Сверить"), "reconcile", "button button-primary");
  } else if (item.status === "proposed") {
    add(uiText("Уточнить и принять"), "accept", "button button-primary", targetBlocked);
    if (item.action !== "add_alias") add(uiText("Сделать алиасом…"), "merge_alias", "button button-secondary", targetBlocked);
    add(uiText("Отклонить"), "archive", "pager-action");
  } else if (item.status === "active") {
    add(uiText("Изменить"), "edit");
    add(uiText("В архив"), "archive", "pager-action");
  } else if (item.status === "archived") {
    add(uiText("Восстановить"), "restore");
  }
  add(uiText("Забыть"), "forget", "pager-action pref-forget");
  td.append(tools);
  return td;
}

function renderGlossaryRow(ctx, item, titleMap) {
  const tr = el("tr", {dataset: {glId: item.id, glStatus: item.status}});
  const termTd = el("td", {className: "gl-term-cell", dataset: {label: uiText("Термин")}});
  const badges = el("div", {className: "ctx-badges"}, node("span", "gl-badge", formatScopeLabel(item, titleMap)));
  if (item.action === "add_alias") badges.append(node("span", "gl-badge", uiText("Алиасы")));
  else if (item.targetTermId) badges.append(node("span", "gl-badge", uiText("Правка термина")));
  if (item.status === "needs_review") badges.append(node("span", "gl-badge gl-badge-warn", glossaryStatuses.needs_review));
  if (item.brokenScope) badges.append(node("span", "gl-badge gl-badge-warn", uiText("Нарушена область")));
  if (item.targetStatus === "needs_review") badges.append(node("span", "gl-badge gl-badge-warn", uiText("Требует сверки")));
  if (item.origin === "agent_proposal" && item.status === "proposed") {
    badges.append(node("span", "muted", glossaryOrigins.agent_proposal));
  }
  termTd.append(node("strong", "gl-term-name", item.term), badges);
  if (item.question) termTd.append(node("p", "gl-question", `${uiText("Уточнить")}: ${item.question}`));
  if (item.targetStatus === "needs_review") {
    termTd.append(node("p", "gl-question", uiText("Целевой термин требует сверки. Сначала сверьте его в таблице словаря, затем принимайте алиас или правку.")));
  }
  tr.append(termTd, renderAliasesCell(item.aliases), renderDefinitionCell(ctx, item), renderActionsCell(ctx, item));
  return tr;
}

export function renderGlossaryProposalCard(ctx, item) {
  const id = item.id || item.proposalId || "";
  const titleMap = buildScopeTitleMap(ctx.directions, ctx.projects);
  const isTargetReview = item.targetStatus === "needs_review";
  const card = el("article", {
    className: "ctx-card gl-proposal-card",
    dataset: {status: item.status || "proposed", kind: "glossary_proposal", id},
  });
  const kindLabel = item.action === "add_alias"
    ? uiText("Словарь · алиас")
    : item.targetTermId ? uiText("Словарь · правка термина") : uiText("Словарь · новый термин");
  const badges = el("div", {className: "ctx-badges"},
    node("span", "ctx-badge", glossaryStatuses[item.status] || glossaryStatuses.proposed),
    node("span", "ctx-badge", kindLabel),
    node("span", "muted", formatScopeLabel(item, titleMap)),
    node("span", "muted", glossaryOrigins[item.origin] || glossaryOrigins.agent_proposal));
  card.append(badges, node("h3", "ctx-card-title", item.term || id));
  const metaParts = [
    Array.isArray(item.aliases) && item.aliases.length ? `${uiText("Алиасы")}: ${item.aliases.join(", ")}` : "",
    item.outputForm ? `${uiText("В отчётах")}: ${item.outputForm}` : "",
    Array.isArray(item.sources) && item.sources.length ? `${uiText("Источники")}: ${item.sources.join(", ")}` : "",
    item.proposedAt || item.createdAt ? formatGlossaryDateTime(item.proposedAt || item.createdAt) : "",
  ].filter(Boolean);
  if (metaParts.length) card.append(node("p", "muted ctx-meta", metaParts.join(" · ")));
  if (item.question) card.append(node("p", "pref-caution", `${uiText("Уточнить")}: ${item.question}`));
  if (item.definition) card.append(node("p", "ctx-condition", item.definition));
  if (Array.isArray(item.conflicts) && item.conflicts.length) {
    card.append(node("p", "pref-caution", uiText("Возможен конфликт с действующим термином в области — проверьте или добавьте алиасом.")));
  }
  if (isTargetReview && item.status !== "needs_review") {
    card.append(node("p", "pref-caution", uiText("Целевой термин требует сверки. Сначала сверьте его в таблице словаря, затем принимайте алиас или правку.")));
  }
  const tools = el("div", {className: "work-tools"});
  if (item.status === "needs_review") {
    tools.append(button(uiText("Сверить"), "button button-primary", () => openGlossaryEditor(ctx, "reconcile", item)));
  } else {
    const acceptBtn = button(uiText("Уточнить и принять"), "button button-primary", () => openGlossaryEditor(ctx, "accept", item));
    acceptBtn.disabled = isTargetReview;
    tools.append(acceptBtn);
    if (item.action !== "add_alias") {
      const mergeBtn = button(uiText("Сделать алиасом…"), "button button-secondary", () => openGlossaryEditor(ctx, "merge_alias", item));
      mergeBtn.disabled = isTargetReview;
      tools.append(mergeBtn);
    }
    tools.append(button(uiText("Отклонить"), "button button-secondary", () => openGlossaryEditor(ctx, "archive", item)));
  }
  card.append(tools);
  return card;
}

export function renderGlossaryInboxSection(container, glCtx, glData, glErr, {
  offset = 0, limit = 20, onPage = null, onRetry = null,
} = {}) {
  if (glErr) {
    container.append(el("div", {className: "gl-inbox-err"},
      notice(describeGlossaryError(glErr)), button(uiText("Повторить"), "button button-secondary", () => onRetry?.())));
    return;
  }
  const glItems = Array.isArray(glData?.items) ? glData.items : [];
  if (glData && !glData.enabled && glItems.length) {
    container.append(node("p", "pref-caution", uiText("Словарь на паузе. Включите «Использовать словарь», чтобы подтверждённые термины применялись.")));
  }
  for (const item of glItems) container.append(renderGlossaryProposalCard(glCtx, item));
  const total = glData?.total ?? glItems.length;
  if (offset > 0 || glData?.nextOffset != null || total > limit) {
    const pager = el("div", {className: "pager", dataset: {glInboxPager: "1"}},
      node("span", "pager-range", `${uiText("Всего записей: ")}${total}`));
    if (offset > 0) pager.append(button(uiText("Назад"), "pager-action", () => onPage?.(Math.max(0, offset - limit))));
    if (glData?.nextOffset != null) pager.append(button(uiText("Дальше"), "pager-action", () => onPage?.(glData.nextOffset)));
    container.append(pager);
  }
}

function renderGlossaryView(ui, ctxRef, data, action, result) {
  const {filter, statusBanner, alertsWrap, switchesBar, scopeSel, resetBtn, tabsNav, tableWrap, pagerWrap, refresh} = ui;
  if (Array.isArray(data.directions) && data.directions.length) ctxRef.directions = data.directions;
  if (Array.isArray(data.projects) && data.projects.length) ctxRef.projects = data.projects;
  ctxRef.revision = data.revision || "";
  ctxRef.enabled = Boolean(data.enabled);
  ctxRef.proposals = Boolean(data.proposals);
  ctxRef.items = Array.isArray(data.items) ? data.items : [];

  statusBanner.hidden = !result;
  if (result) statusBanner.textContent = action === "forget" ? uiText("Термин удалён из словаря.") : uiText("Изменения сохранены.");

  alertsWrap.replaceChildren();
  if (!data.enabled) {
    alertsWrap.append(node("p", "pref-caution", uiText("Словарь на паузе. Включите «Использовать словарь», чтобы ИИ видел подтверждённые термины.")));
  }
  if (Array.isArray(data.issues) && data.issues.length) {
    alertsWrap.append(el("p", {className: "pref-caution"},
      uiText("Есть карточки словаря, требующие сверки. "),
      link(uiText("Проверить хранилище"), "#check", "text-link")));
  }
  if (Number(data.legacyP5Count) > 0) {
    alertsWrap.append(el("p", {className: "gl-legacy-banner"},
      `${uiText("В хранилище есть устаревшие файлы P5")}: ${data.legacyP5Count}. `,
      uiText("Они не удаляются автоматически; при необходимости перенесите правила в "),
      link(uiText("Ситуативные навыки"), "#personalization?section=context", "text-link"), "."));
  }

  switchesBar.replaceChildren(
    el("div", {className: "gl-switch-item"}, node("span", "", uiText("Использовать словарь")),
      buildToggleSwitch(ctxRef, "enabled", uiText("Использовать словарь"), data.enabled)),
    el("div", {className: "gl-switch-item"}, node("span", "", uiText("Предложения из чата")),
      buildToggleSwitch(ctxRef, "proposals", uiText("Предложения из чата"), data.proposals, !data.enabled)),
  );

  if (scopeSel.options.length <= 2 && (ctxRef.directions.length || ctxRef.projects.length)) {
    const fresh = buildScopeSelect("glScope", ctxRef.directions, ctxRef.projects, filter.scopeCode, uiText("Все области"));
    scopeSel.replaceChildren(...fresh.children);
    scopeSel.value = filter.scopeCode;
  }
  resetBtn.hidden = !filter.query && !filter.scopeCode;

  tabsNav.replaceChildren();
  const counts = data.counts || {};
  for (const [tab, label] of Object.entries(glossaryTabLabels)) {
    const tabBtn = button(label, "", () => {
      filter.status = tab;
      filter.offset = 0;
      refresh();
    });
    tabBtn.append(node("span", "pref-count", counts[tab] ?? 0));
    tabBtn.dataset.glTab = tab;
    if (filter.status === tab) tabBtn.setAttribute("aria-current", "page");
    tabsNav.append(tabBtn);
  }

  tableWrap.replaceChildren();
  const items = ctxRef.items;
  if (!items.length) {
    tableWrap.append(node("p", "empty-state", emptyGlossaryMessage(filter.status, Boolean(filter.query.trim() || filter.scopeCode))));
  } else {
    const titleMap = buildScopeTitleMap(ctxRef.directions, ctxRef.projects);
    const table = el("table", {className: "gl-table"},
      el("thead", {}, el("tr", {},
        node("th", "", uiText("Термин")),
        node("th", "", uiText("Алиасы / ASR")),
        node("th", "", uiText("Значение и написание")),
        node("th", "", uiText("Действия")))),
      el("tbody", {}, ...items.map(item => renderGlossaryRow(ctxRef, item, titleMap))));
    tableWrap.append(table);
  }

  pagerWrap.replaceChildren(node("span", "pager-range", `${uiText("Всего записей: ")}${data.total ?? items.length}`));
  if (filter.offset > 0) {
    pagerWrap.append(button(uiText("Назад"), "pager-action", () => {
      filter.offset = Math.max(0, filter.offset - filter.limit);
      refresh();
    }));
  }
  if (data.nextOffset != null) {
    pagerWrap.append(button(uiText("Дальше"), "pager-action", () => {
      filter.offset = data.nextOffset;
      refresh();
    }));
  }
}

export async function mountGlossaryPanel(host, {
  api, binding = undefined, vault = "", root = "", directions = [], projects = [], params = null, onChanged = null,
}) {
  const filter = initGlossaryFilter(params);
  let seq = 0, searchSeq = 0, searchTimer = null;

  const rootSection = el("section", {className: "gl-panel", "aria-label": uiText("Словарь")});
  const statusBanner = el("p", {role: "status", className: "pref-saved", hidden: true});
  const alertsWrap = el("div", {className: "pref-grid"});
  const controlsWrap = el("div", {className: "gl-controls"});
  const tabsNav = el("nav", {className: "pref-tabs", "aria-label": uiText("Статус терминов")});
  const tableWrap = el("div", {className: "gl-table-wrap"});
  const pagerWrap = el("div", {className: "pager"});

  const searchInput = el("input", {
    type: "search", name: "glQuery", value: filter.query,
    placeholder: uiText("Поиск по термину, алиасам или значению…"),
  });
  searchInput.setAttribute("aria-label", uiText("Поиск по словарю"));
  const scopeSel = buildScopeSelect("glScope", directions, projects, filter.scopeCode, uiText("Все области"));
  scopeSel.setAttribute("aria-label", uiText("Фильтр области"));
  const resetBtn = button(uiText("Сбросить фильтры"), "text-link", () => {
    filter.query = ""; filter.scopeCode = ""; filter.offset = 0;
    searchInput.value = ""; scopeSel.value = ""; refresh(); searchInput.focus();
  });

  const ctxRef = {
    api, binding, vault, root, directions, projects,
    revision: "", enabled: true, proposals: true, items: [],
    refresh: async (action = "", result = null) => {
      if (action === "create") { filter.status = "active"; filter.offset = 0; }
      await refresh(action, result);
      if (action && onChanged) onChanged(action, result);
    },
  };

  const lookupBtn = button(uiText("Проверить поиск"), "button button-secondary", () => openGlossaryLookupModal(ctxRef));
  lookupBtn.dataset.glAction = "lookup";
  const createBtn = button(uiText("Добавить термин"), "button button-primary", () => openGlossaryEditor(ctxRef, "create"));
  createBtn.prepend(icon("plus", 17));
  createBtn.dataset.glAction = "create";

  const headBar = el("div", {className: "pref-bar"},
    node("h2", "work-heading", uiText("Словарь")), el("div", {className: "work-tools"}, lookupBtn, createBtn));
  const switchesBar = el("div", {className: "gl-switches"});
  const filtersBar = el("div", {className: "gl-filters"}, searchInput, scopeSel, resetBtn);
  controlsWrap.append(switchesBar, filtersBar);
  rootSection.append(headBar, statusBanner, alertsWrap, controlsWrap, tabsNav, tableWrap, pagerWrap);
  host.replaceChildren(rootSection);

  const uiRefs = {filter, statusBanner, alertsWrap, switchesBar, scopeSel, resetBtn, tabsNav, tableWrap, pagerWrap, refresh};

  async function refresh(action = "", result = null) {
    if (!host.isConnected) return;
    const ticket = ++seq;
    const payload = {status: filter.status, offset: filter.offset, limit: filter.limit};
    if (filter.query.trim()) payload.query = filter.query.trim();
    if (filter.scopeCode) {
      const parsed = parseScopeCode(filter.scopeCode);
      payload.scope = parsed.scope;
      if (parsed.scopeId) payload.scopeId = parsed.scopeId;
    } else payload.scope = "all";
    try {
      const data = await glossaryView(payload, api, binding);
      if (ticket !== seq || !host.isConnected) return;
      renderGlossaryView(uiRefs, ctxRef, data, action, result);
    } catch (error) {
      if (ticket !== seq || !host.isConnected) return;
      tableWrap.replaceChildren(notice(describeGlossaryError(error)), button(uiText("Повторить"), "button button-secondary", () => refresh()));
    }
  }

  searchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    const mySeq = ++searchSeq;
    filter.query = searchInput.value; filter.offset = 0;
    searchTimer = setTimeout(() => { if (mySeq === searchSeq) refresh(); }, 180);
  });
  searchInput.addEventListener("keydown", ev => {
    if (ev.key === "Enter") {
      ev.preventDefault(); clearTimeout(searchTimer); searchSeq++;
      filter.query = searchInput.value; filter.offset = 0; refresh();
    }
  });
  scopeSel.addEventListener("change", () => { filter.scopeCode = scopeSel.value; filter.offset = 0; refresh(); });

  await refresh();
}
