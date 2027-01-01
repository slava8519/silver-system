import {uiText} from "../shared/i18n.js";
import {button, counted, el, link, node, notice} from "../shared/dom.js";
import {renderPager} from "../shared/pager.js";
import {
  buildScopeTitleMap, defaultGlossarySettings, describeGlossaryError, formatGlossaryDateTime,
  formatScopeLabel, glossaryOrigins, glossaryStatuses, isQueueOnlyProposal,
} from "./glossary-labels.js";
import {buildScopeSelect, openGlossaryEditor} from "./glossary-editor.js";
import {
  openGlossaryBulkModal, quickRejectDuplicate, renderBulkActionBar, renderCollisionBadge,
  renderOpResultBanner, renderQuickFilterBar, renderStaleBadge,
} from "./glossary-bulk.js";

export {
  openGlossaryBulkModal, quickRejectDuplicate, renderBulkActionBar, renderCollisionBadge,
  renderOpResultBanner, renderQuickFilterBar, renderStaleBadge,
};

export function renderGlossaryProposalCard(ctx, item, {selectable = false, selected = false, onToggleSelect = null} = {}) {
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
  const originKey = item.effectiveOrigin || item.origin || "agent_proposal";
  const badges = el("div", {className: "ctx-badges"},
    node("span", "ctx-badge", glossaryStatuses[item.status] || glossaryStatuses.proposed),
    node("span", "ctx-badge", kindLabel),
    node("span", "muted", formatScopeLabel(item, titleMap)),
    node("span", "muted", glossaryOrigins[originKey] || glossaryOrigins.agent_proposal));
  if (Number.isInteger(item.sourceCount)) {
    badges.append(node("span", "gl-badge", counted(item.sourceCount, [uiText("источник"), uiText("источника"), uiText("источников")])));
  }
  const staleBadge = renderStaleBadge(item, ctx.settings);
  if (staleBadge) badges.append(staleBadge);

  const head = el("div", {className: "gl-card-head"});
  if (selectable && item.status === "proposed" && !isQueueOnlyProposal(item) && item.id) {
    const check = el("input", {
      type: "checkbox", className: "gl-select-check", checked: Boolean(selected),
      "aria-label": `${uiText("Выбрать термин")} ${item.term || id}`,
      dataset: {glSelectId: String(item.id)},
    });
    check.addEventListener("change", () => onToggleSelect?.(String(item.id), Boolean(check.checked)));
    head.append(check);
  }
  head.append(node("h3", "ctx-card-title", item.term || id));
  card.append(badges, head);

  const stamp = item.lastSeenAt || item.proposedAt || item.createdAt || "";
  const metaParts = [
    Array.isArray(item.aliases) && item.aliases.length ? `${uiText("Алиасы")}: ${item.aliases.join(", ")}` : "",
    item.outputForm ? `${uiText("В отчётах")}: ${item.outputForm}` : "",
    Array.isArray(item.sources) && item.sources.length ? `${uiText("Источники")}: ${item.sources.join(", ")}` : "",
    stamp ? formatGlossaryDateTime(stamp) : "",
  ].filter(Boolean);
  if (metaParts.length) card.append(node("p", "muted ctx-meta", metaParts.join(" · ")));

  const collisionEl = renderCollisionBadge(item, item.activeCollision ? (btn => quickRejectDuplicate(ctx, item, btn)) : null);
  if (collisionEl) card.append(collisionEl);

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

function renderTriageDraftBanners(container, pendingDrafts) {
  if (!Array.isArray(pendingDrafts) || !pendingDrafts.length) return;
  for (const draft of pendingDrafts) {
    if (!draft?.draftId) continue;
    const opsCount = Number(draft.operationCount || 0);
    const opsText = counted(opsCount, [uiText("операция"), uiText("операции"), uiText("операций")]);
    const href = "#drafts?draftId=" + encodeURIComponent(draft.draftId);
    container.append(el("div", {className: "gl-triage-banner", dataset: {glTriageBanner: draft.draftId}},
      node("span", "", `${uiText("Готов черновик разбора словаря")} (${opsText}) →`),
      link(uiText("Открыть в Черновиках"), href, "text-link")));
  }
}

function renderInboxFilters(container, glCtx, settings, glData, filterState, onFilterChange) {
  if (!filterState || !onFilterChange) return;
  const chips = renderQuickFilterBar({
    activeChip: filterState.chip,
    ttlDays: settings.proposedTtlDays,
    counts: glData?.proposalCounts || null,
    onChip: chip => onFilterChange({chip, offset: 0}),
  });
  const searchInput = el("input", {
    type: "search", name: "glInboxQuery", value: filterState.query || "",
    placeholder: uiText("Поиск по термину, алиасам или значению…"),
    "aria-label": uiText("Поиск по словарю"),
  });
  searchInput.addEventListener("keydown", ev => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      onFilterChange({query: searchInput.value, offset: 0});
    }
  });
  searchInput.addEventListener("search", () => {
    if (searchInput.value !== filterState.query) onFilterChange({query: searchInput.value, offset: 0});
  });
  searchInput.addEventListener("change", () => {
    if (searchInput.value !== filterState.query) onFilterChange({query: searchInput.value, offset: 0});
  });
  const scopeSel = buildScopeSelect("glInboxScope", glCtx.directions, glCtx.projects, filterState.scopeCode || "", uiText("Все области"));
  scopeSel.setAttribute("aria-label", uiText("Фильтр области"));
  scopeSel.addEventListener("change", () => onFilterChange({scopeCode: scopeSel.value, offset: 0}));
  const controls = el("div", {className: "gl-filters"}, searchInput, scopeSel);
  if (filterState.chip !== "all" || filterState.scopeCode || filterState.query?.trim()) {
    controls.append(button(uiText("Сбросить фильтры"), "text-link", () => onFilterChange({chip: "all", scopeCode: "", query: "", offset: 0})));
  }
  container.append(chips, controls);
}

export function renderGlossaryInboxSection(container, glCtx, glData, glErr, {
  offset = 0, limit = 20, onPage = null, onRetry = null,
  filterState = null, onFilterChange = null, selectedIds = null, onSelectionChange = null,
  lastAction = "", lastResult = null, standalone = false,
} = {}) {
  const host = standalone ? container : el("section", {className: "pref-subpanel", dataset: {proposalSection: "glossary"}});
  const settings = defaultGlossarySettings(glData?.settings);
  glCtx.settings = settings;
  const counts = glData?.proposalCounts || null;
  const glItems = Array.isArray(glData?.items) ? glData.items : [];

  if (!standalone) {
    const headerTools = el("div", {className: "work-tools"});
    if (glData && !glErr) {
      const pauseLabel = glData.proposals !== false
        ? uiText("Приостановить новые предложения")
        : uiText("Возобновить предложения");
      const pauseBtn = button(pauseLabel, "text-link", () => openGlossaryEditor(glCtx, "configure", {
        ...settings, enabled: glData.enabled !== false, proposals: !(glData.proposals !== false),
      }));
      pauseBtn.dataset.glInboxPause = "1";
      headerTools.append(pauseBtn);
    }
    const backlogCount = counts?.backlog ?? 0;
    if (counts && backlogCount > 0) {
      const blLink = link(
        `${uiText("Бэклог разовых")}: ${backlogCount}`,
        "#personalization?section=glossary&status=proposed&visibility=backlog",
        "text-link",
      );
      blLink.dataset.glBacklogLink = "1";
      headerTools.append(blLink);
    }
    headerTools.append(link(uiText("Словарь"), "#personalization?section=glossary&status=proposed", "text-link"));
    const heading = el("h3", {className: "pref-subhead"}, uiText("Словарь терминов (на уточнении)"));
    if (counts && Number.isInteger(counts.inbox)) heading.append(" ", node("span", "pref-count", counts.inbox));
    host.append(el("div", {className: "pref-bar"}, heading, headerTools));
    container.append(host);
  }

  if (glErr) {
    host.append(el("div", {className: "gl-inbox-err"},
      notice(describeGlossaryError(glErr)), button(uiText("Повторить"), "button button-secondary", () => onRetry?.())));
    return;
  }

  renderTriageDraftBanners(host, glData?.pendingTriageDrafts);
  if (lastResult) {
    const banner = renderOpResultBanner(lastResult, lastAction);
    if (banner) host.append(banner);
  }
  if (glData && !glData.enabled && glItems.length) {
    host.append(node("p", "pref-caution", uiText("Словарь на паузе. Включите «Использовать словарь», чтобы подтверждённые термины применялись.")));
  }

  renderInboxFilters(host, glCtx, settings, glData, filterState, onFilterChange);

  const selectable = Boolean(selectedIds && onSelectionChange);
  if (selectable) {
    const bulkBar = renderBulkActionBar({
      items: glItems,
      selectedIds,
      staleCount: counts?.stale || 0,
      onToggleAll: (checked, ids) => {
        const next = new Set(selectedIds);
        for (const id of ids) {
          if (checked) next.add(id);
          else next.delete(id);
        }
        onSelectionChange(next);
      },
      onBulkArchive: chosen => openGlossaryBulkModal(glCtx, "bulk_archive", chosen),
      onBulkDefer: chosen => openGlossaryBulkModal(glCtx, "bulk_defer", chosen),
      onArchiveStale: () => openGlossaryBulkModal(glCtx, "archive_stale", []),
    });
    if (bulkBar) host.append(bulkBar);
  }

  if (!glItems.length && filterState && (filterState.chip !== "all" || filterState.scopeCode || filterState.query?.trim())) {
    host.append(node("p", "empty-state", uiText("По этим фильтрам терминов не найдено.")));
  } else if (!glItems.length && !standalone && (counts?.backlog || 0) > 0) {
    host.append(node("p", "empty-state", uiText("Во Входящих терминов нет. Разовые кандидаты находятся в бэклоге.")));
  }

  for (const item of glItems) {
    host.append(renderGlossaryProposalCard(glCtx, item, {
      selectable,
      selected: selectable && selectedIds.has(String(item.id || "")),
      onToggleSelect: (id, checked) => {
        const next = new Set(selectedIds);
        if (checked) next.add(id);
        else next.delete(id);
        onSelectionChange(next);
      },
    }));
  }

  const total = glData?.total ?? glItems.length;
  if (offset > 0 || glData?.nextOffset != null || total > limit) {
    const pager = renderPager({
      offset, limit, total, shown: glItems.length,
      hasPrev: offset > 0, hasNext: glData?.nextOffset != null,
      alwaysRender: true,
      rangeText: `${uiText("Всего записей: ")}${total}`,
      onPrev: () => onPage?.(Math.max(0, offset - limit)),
      onNext: () => onPage?.(glData.nextOffset),
      nodeFn: node, buttonFn: button,
    });
    pager.dataset.glInboxPager = "1";
    host.append(pager);
  }
}
