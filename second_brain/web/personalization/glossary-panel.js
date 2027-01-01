import {uiText} from "../shared/i18n.js";
import {button, counted, el, link, node, notice} from "../shared/dom.js";
import {obsidianOpenUrl} from "../shared/obsidian.js";
import {glossaryView} from "../shared/api.js";
import {renderPager} from "../shared/pager.js";
import {
  applyQuickFilterToPayload, buildScopeTitleMap, defaultGlossarySettings, describeGlossaryError,
  emptyGlossaryMessage, formatAliasesPreview, formatScopeLabel, glossaryCardPath, glossaryOrigins,
  glossaryStatuses, glossaryTabLabels, isQueueOnlyProposal, parseScopeCode, scopeCode,
} from "./glossary-labels.js";
import {
  buildScopeSelect, openGlossaryEditor, renderGlossaryHead, renderGlossarySettingsBar,
} from "./glossary-settings.js";
import {
  openGlossaryBulkModal, quickRejectDuplicate, renderBulkActionBar, renderCollisionBadge,
  renderGlossaryInboxSection, renderGlossaryProposalCard, renderOpResultBanner,
  renderQuickFilterBar, renderStaleBadge,
} from "./glossary-inbox.js";

export {renderGlossaryInboxSection, renderGlossaryProposalCard};

function initGlossaryFilter(params) {
  const get = k => (typeof params?.get === "function" ? params.get(k) : params?.[k]) || "";
  const rawStatus = get("status");
  const status = Object.hasOwn(glossaryTabLabels, rawStatus) ? rawStatus : "active";
  const rawScope = get("scope");
  const rawScopeId = get("scopeId");
  const initialScope = rawScope && rawScope !== "all" ? scopeCode(rawScope, rawScopeId) : "";
  const rawVis = get("visibility");
  const visibility = ["inbox", "backlog", "all"].includes(rawVis) ? rawVis : "";
  const offsetRaw = Number(get("offset"));
  return {
    query: get("query"),
    status,
    scopeCode: initialScope,
    visibility,
    chip: "all",
    offset: Number.isInteger(offsetRaw) && offsetRaw >= 0 ? offsetRaw : 0,
    limit: 25,
  };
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

function renderGlossaryRow(ctx, item, titleMap, {selectable = false, selected = false, onToggleSelect = null} = {}) {
  const tr = el("tr", {dataset: {glId: item.id, glStatus: item.status}});
  if (selectable) {
    const selTd = el("td", {className: "gl-select-cell", dataset: {label: uiText("Выбор")}});
    if (item.status === "proposed" && !isQueueOnlyProposal(item) && item.id) {
      const check = el("input", {
        type: "checkbox", className: "gl-select-check", checked: Boolean(selected),
        "aria-label": `${uiText("Выбрать термин")} ${item.term || item.id}`,
        dataset: {glSelectId: String(item.id)},
      });
      check.addEventListener("change", () => onToggleSelect?.(String(item.id), Boolean(check.checked)));
      selTd.append(check);
    }
    tr.append(selTd);
  }
  const termTd = el("td", {className: "gl-term-cell", dataset: {label: uiText("Термин")}});
  const badges = el("div", {className: "ctx-badges"}, node("span", "gl-badge", formatScopeLabel(item, titleMap)));
  if (item.action === "add_alias") badges.append(node("span", "gl-badge", uiText("Алиасы")));
  else if (item.targetTermId) badges.append(node("span", "gl-badge", uiText("Правка термина")));
  if (item.status === "needs_review") badges.append(node("span", "gl-badge gl-badge-warn", glossaryStatuses.needs_review));
  if (item.brokenScope) badges.append(node("span", "gl-badge gl-badge-warn", uiText("Нарушена область")));
  if (item.targetStatus === "needs_review") badges.append(node("span", "gl-badge gl-badge-warn", uiText("Требует сверки")));
  if (item.status === "proposed") {
    const originKey = item.effectiveOrigin || item.origin || "";
    if (glossaryOrigins[originKey] && originKey !== "owner_entry") badges.append(node("span", "muted", glossaryOrigins[originKey]));
    if (Number.isInteger(item.sourceCount)) {
      badges.append(node("span", "gl-badge", counted(item.sourceCount, [uiText("источник"), uiText("источника"), uiText("источников")])));
    }
    const staleBadge = renderStaleBadge(item, ctx.settings);
    if (staleBadge) badges.append(staleBadge);
  }
  termTd.append(node("strong", "gl-term-name", item.term), badges);
  const collisionEl = item.status === "proposed"
    ? renderCollisionBadge(item, item.activeCollision ? (btn => quickRejectDuplicate(ctx, item, btn)) : null)
    : null;
  if (collisionEl) termTd.append(collisionEl);
  if (item.question) termTd.append(node("p", "gl-question", `${uiText("Уточнить")}: ${item.question}`));
  if (item.targetStatus === "needs_review") {
    termTd.append(node("p", "gl-question", uiText("Целевой термин требует сверки. Сначала сверьте его в таблице словаря, затем принимайте алиас или правку.")));
  }
  tr.append(termTd, renderAliasesCell(item.aliases), renderDefinitionCell(ctx, item), renderActionsCell(ctx, item));
  return tr;
}

function renderProposedToolbar(ui, ctxRef, data) {
  const {filter, proposedToolsWrap, selectedIds, renderTable, refresh} = ui;
  proposedToolsWrap.replaceChildren();
  if (filter.status !== "proposed") {
    proposedToolsWrap.hidden = true;
    return;
  }
  proposedToolsWrap.hidden = false;
  const settings = defaultGlossarySettings(data?.settings);
  const counts = data?.proposalCounts || null;
  const chips = renderQuickFilterBar({
    activeChip: filter.visibility === "backlog" && filter.chip === "all" ? "single" : filter.chip,
    ttlDays: settings.proposedTtlDays,
    counts,
    onChip: chipKey => {
      filter.chip = chipKey;
      filter.visibility = "";
      filter.offset = 0;
      selectedIds.clear();
      refresh();
    },
  });
  proposedToolsWrap.append(chips);
  const bulkBar = renderBulkActionBar({
    items: ctxRef.items,
    selectedIds,
    staleCount: counts?.stale || 0,
    onToggleAll: (checked, ids) => {
      for (const id of ids) {
        if (checked) selectedIds.add(id);
        else selectedIds.delete(id);
      }
      renderProposedToolbar(ui, ctxRef, data);
      renderTable(data);
    },
    onBulkArchive: chosen => openGlossaryBulkModal(ctxRef, "bulk_archive", chosen),
    onBulkDefer: chosen => openGlossaryBulkModal(ctxRef, "bulk_defer", chosen),
    onArchiveStale: () => openGlossaryBulkModal(ctxRef, "archive_stale", []),
  });
  if (bulkBar) proposedToolsWrap.append(bulkBar);
}

function renderGlossaryTable(ui, ctxRef, data) {
  const {filter, tableWrap, selectedIds} = ui;
  tableWrap.replaceChildren();
  const items = ctxRef.items;
  const hasFilters = Boolean(filter.query.trim() || filter.scopeCode || (filter.status === "proposed" && (filter.chip !== "all" || filter.visibility)));
  if (!items.length) {
    tableWrap.append(node("p", "empty-state", emptyGlossaryMessage(filter.status, hasFilters)));
    return;
  }
  const selectable = filter.status === "proposed";
  const titleMap = buildScopeTitleMap(ctxRef.directions, ctxRef.projects);
  const headCells = [
    ...(selectable ? [node("th", "gl-select-col", uiText("Выбор"))] : []),
    node("th", "", uiText("Термин")),
    node("th", "", uiText("Алиасы / ASR")),
    node("th", "", uiText("Значение и написание")),
    node("th", "", uiText("Действия")),
  ];
  const table = el("table", {className: "gl-table"},
    el("thead", {}, el("tr", {}, ...headCells)),
    el("tbody", {}, ...items.map(item => renderGlossaryRow(ctxRef, item, titleMap, {
      selectable,
      selected: selectable && selectedIds.has(String(item.id || "")),
      onToggleSelect: (id, checked) => {
        if (checked) selectedIds.add(id);
        else selectedIds.delete(id);
        renderProposedToolbar(ui, ctxRef, data);
      },
    }))));
  tableWrap.append(table);
}

function renderGlossaryView(ui, ctxRef, data, action, result) {
  const {filter, statusBannerHost, alertsWrap, switchesBar, scopeSel, resetBtn, tabsNav, pagerWrap, refresh} = ui;
  if (Array.isArray(data.directions) && data.directions.length) ctxRef.directions = data.directions;
  if (Array.isArray(data.projects) && data.projects.length) ctxRef.projects = data.projects;
  ctxRef.revision = data.revision || "";
  ctxRef.enabled = Boolean(data.enabled);
  ctxRef.proposals = Boolean(data.proposals);
  ctxRef.settings = defaultGlossarySettings(data.settings);
  ctxRef.items = Array.isArray(data.items) ? data.items : [];

  statusBannerHost.replaceChildren();
  const banner = renderOpResultBanner(result, action);
  statusBannerHost.hidden = !banner;
  if (banner) statusBannerHost.append(banner);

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

  renderGlossarySettingsBar(switchesBar, ctxRef, data);

  if (scopeSel.options.length <= 2 && (ctxRef.directions.length || ctxRef.projects.length)) {
    const fresh = buildScopeSelect("glScope", ctxRef.directions, ctxRef.projects, filter.scopeCode, uiText("Все области"));
    scopeSel.replaceChildren(...fresh.children);
    scopeSel.value = filter.scopeCode;
  }
  resetBtn.hidden = !filter.query && !filter.scopeCode && !(filter.status === "proposed" && (filter.chip !== "all" || filter.visibility));

  tabsNav.replaceChildren();
  const counts = data.counts || {};
  for (const [tab, label] of Object.entries(glossaryTabLabels)) {
    const tabBtn = button(label, "", () => {
      filter.status = tab;
      filter.offset = 0;
      if (tab !== "proposed") { filter.chip = "all"; filter.visibility = ""; }
      ui.selectedIds.clear();
      refresh();
    });
    tabBtn.append(node("span", "pref-count", counts[tab] ?? 0));
    tabBtn.dataset.glTab = tab;
    if (filter.status === tab) tabBtn.setAttribute("aria-current", "page");
    tabsNav.append(tabBtn);
  }

  renderProposedToolbar(ui, ctxRef, data);
  renderGlossaryTable(ui, ctxRef, data);

  const items = ctxRef.items;
  const nextPager = renderPager({
    offset: filter.offset, limit: filter.limit,
    total: data.total ?? items.length, shown: items.length,
    hasPrev: filter.offset > 0, hasNext: data.nextOffset != null,
    alwaysRender: true,
    rangeText: `${uiText("Всего записей: ")}${data.total ?? items.length}`,
    onPrev: () => { filter.offset = Math.max(0, filter.offset - filter.limit); ui.selectedIds.clear(); refresh(); },
    onNext: () => { filter.offset = data.nextOffset; ui.selectedIds.clear(); refresh(); },
    nodeFn: node, buttonFn: button,
  });
  pagerWrap.replaceChildren(...nextPager.childNodes);
}

export async function mountGlossaryPanel(host, {
  api, binding = undefined, vault = "", root = "", directions = [], projects = [], params = null, onChanged = null,
}) {
  const filter = initGlossaryFilter(params);
  const selectedIds = new Set();
  let seq = 0, searchSeq = 0, searchTimer = null;

  const rootSection = el("section", {className: "gl-panel", "aria-label": uiText("Словарь")});
  const statusBannerHost = el("div", {className: "gl-status-host", hidden: true});
  const alertsWrap = el("div", {className: "pref-grid"});
  const controlsWrap = el("div", {className: "gl-controls"});
  const tabsNav = el("nav", {className: "pref-tabs", "aria-label": uiText("Статус терминов")});
  const proposedToolsWrap = el("div", {className: "gl-proposed-tools", hidden: true});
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
    filter.query = ""; filter.scopeCode = ""; filter.chip = "all"; filter.visibility = ""; filter.offset = 0;
    selectedIds.clear();
    searchInput.value = ""; scopeSel.value = ""; refresh(); searchInput.focus();
  });

  const ctxRef = {
    api, binding, vault, root, directions, projects,
    revision: "", enabled: true, proposals: true, settings: defaultGlossarySettings(), items: [],
    refresh: async (action = "", result = null) => {
      selectedIds.clear();
      if (action === "create") { filter.status = "active"; filter.offset = 0; }
      await refresh(action, result);
      if (action && onChanged) onChanged(action, result);
    },
  };

  const headBar = renderGlossaryHead(ctxRef);
  const switchesBar = el("div", {className: "gl-switches"});
  const filtersBar = el("div", {className: "gl-filters"}, searchInput, scopeSel, resetBtn);
  controlsWrap.append(switchesBar, filtersBar);
  rootSection.append(headBar, statusBannerHost, alertsWrap, controlsWrap, tabsNav, proposedToolsWrap, tableWrap, pagerWrap);
  host.replaceChildren(rootSection);

  const uiRefs = {
    filter, selectedIds, statusBannerHost, alertsWrap, switchesBar, scopeSel,
    resetBtn, tabsNav, proposedToolsWrap, tableWrap, pagerWrap, refresh,
    renderTable: data => renderGlossaryTable(uiRefs, ctxRef, data),
  };

  async function refresh(action = "", result = null) {
    if (!host.isConnected) return;
    const ticket = ++seq;
    let payload = {status: filter.status, offset: filter.offset, limit: filter.limit};
    if (filter.query.trim()) payload.query = filter.query.trim();
    if (filter.scopeCode) {
      const parsed = parseScopeCode(filter.scopeCode);
      payload.scope = parsed.scope;
      if (parsed.scopeId) payload.scopeId = parsed.scopeId;
    } else payload.scope = "all";
    if (filter.status === "proposed") {
      if (filter.chip !== "all") {
        payload = applyQuickFilterToPayload(payload, filter.chip, {defaultVisibility: "all"});
      } else if (filter.visibility) {
        payload.visibility = filter.visibility;
      }
    }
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
