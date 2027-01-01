import {uiText} from "../shared/i18n.js";
import {button, el, link, node, notice, pageHead} from "../shared/dom.js";
import {glossaryProposals, glossaryView, isOwnerSession, postContextAction} from "../shared/api.js";
import {
  buildTargetTitlesMap, describeContextError, mergeTargetTitles, mountContextPanel, renderContextProposalCard,
} from "./context-panel.js";
import {applyQuickFilterToPayload, describeGlossaryError, parseScopeCode} from "./glossary-labels.js";
import {mountGlossaryPanel, renderGlossaryInboxSection} from "./glossary-panel.js";

function sectionNav(active, onSelect) {
  const nav = el("nav", {className: "ctx-section-nav", "aria-label": uiText("Разделы персонализации")});
  for (const [id, label] of [["context", uiText("Ситуативные навыки")], ["glossary", uiText("Словарь")]]) {
    const tab = button(label, "", () => onSelect(id));
    tab.dataset.ctxSection = id;
    if (active === id) tab.setAttribute("aria-current", "page");
    nav.append(tab);
  }
  return nav;
}

export async function personalizationPage(view, params, api) {
  const {name, root, binding} = await api("planning-vault");
  if (!view.isConnected) return;
  const ctxRequest = (endpoint, payload = {}) => postContextAction(endpoint, payload, api, binding);
  let activeSection = params.get("section") === "glossary" ? "glossary" : "context";
  let currentParams = params;
  let cachedAreas = null;
  let revision = 0;

  function switchSection(next) {
    if (activeSection === next) return;
    activeSection = next;
    currentParams = new URLSearchParams();
    if (typeof globalThis.location === "object" && /^#(?:personalization|glossary)/.test(globalThis.location.hash || "")) {
      globalThis.history?.replaceState?.(
        globalThis.history.state, "",
        next === "glossary" ? "#personalization?section=glossary" : "#personalization?section=context",
      );
    }
    refresh();
  }

  async function refresh() {
    if (!view.isConnected) return;
    const ticket = ++revision;
    try {
      const head = pageHead(name, uiText("Навыки и словарь"));
      head.classList.add("pref-head");
      const host = node("div", "ctx-host");
      if (activeSection === "context") {
        const areas = cachedAreas || await glossaryView({limit: 1}, api, binding).catch(() => ({directions: [], projects: []}));
        if (!view.isConnected || ticket !== revision) return;
        cachedAreas = {directions: areas.directions || [], projects: areas.projects || []};
        view.replaceChildren(head, sectionNav("context", switchSection), host);
        await mountContextPanel(host, {
          request: ctxRequest, vault: name, root,
          directions: cachedAreas.directions, projects: cachedAreas.projects,
          params: currentParams,
        });
        return;
      }
      view.replaceChildren(head, sectionNav("glossary", switchSection), host);
      await mountGlossaryPanel(host, {
        api, binding, vault: name, root,
        directions: cachedAreas?.directions || [], projects: cachedAreas?.projects || [],
        params: currentParams,
      });
    } catch (error) {
      if (!view.isConnected || ticket !== revision) return;
      view.replaceChildren(notice(describeGlossaryError(error)), button(uiText("Повторить"), "button button-secondary", () => refresh()));
    }
  }

  await refresh();
}

function queueError(err) {
  if (!err) return null;
  if (err.payload?.code || err.payload?.error) return err;
  return err.status !== 403 && err.status !== 404 ? err : null;
}

function renderContextInboxSection(panel, ctxCtx, ctxData, ctxErr, onRetry) {
  const ctxItems = ctxCtx.items || [];
  const limit = Number(ctxData?.proposalLimit || ctxData?.limit || 50);
  const sub = el("section", {className: "pref-subpanel", dataset: {proposalSection: "context"}});
  const queueBadge = el("span", {
    className: "pref-count",
    dataset: {ctxQueueBadge: "1"},
  }, `${ctxItems.length} / ${limit}`);
  const head = el("div", {className: "pref-bar"},
    el("h3", {className: "pref-subhead"}, uiText("Ситуативные навыки (правила поведения)"), " ", queueBadge),
    el("div", {className: "work-tools"},
      link(uiText("Ситуативные навыки"), "#personalization?section=context", "text-link")));
  sub.append(head);
  if (ctxData && !ctxErr && !ctxData.enabled && ctxItems.length) {
    sub.append(node("p", "pref-caution", uiText("Ситуативные навыки на паузе. После принятия они не применятся, пока режим не включён.")));
  }
  if (ctxErr) {
    sub.append(el("div", {className: "gl-inbox-err"},
      notice(describeContextError(ctxErr)),
      button(uiText("Повторить"), "button button-secondary", onRetry)));
  } else if (!ctxItems.length) {
    sub.append(node("p", "empty-state", uiText("Открытых предложений ситуативных навыков сейчас нет.")));
  } else {
    for (const item of ctxItems) sub.append(renderContextProposalCard(ctxCtx, item));
  }
  panel.append(sub);
}

export async function proposalInbox(view, api, binding) {
  if (!isOwnerSession()) return;
  const ctxRequest = (endpoint, payload = {}) => postContextAction(endpoint, payload, api, binding);
  const panel = node("section", "work-panel pref-library");
  view.append(panel);
  let revision = 0;
  const glLimit = 20;
  const glFilter = {chip: "all", scopeCode: "", query: "", offset: 0};
  let selectedIds = new Set();
  let cachedAreas = {directions: [], projects: []};
  let latestSnapshot = null;

  function buildGlossaryRequest() {
    let payload = applyQuickFilterToPayload({offset: glFilter.offset, limit: glLimit}, glFilter.chip, {defaultVisibility: "inbox"});
    if (glFilter.query.trim()) payload.query = glFilter.query.trim();
    if (glFilter.scopeCode) {
      const parsed = parseScopeCode(glFilter.scopeCode);
      payload.scope = parsed.scope;
      if (parsed.scopeId) payload.scopeId = parsed.scopeId;
    }
    return payload;
  }

  function renderPanel(snapshot) {
    const {glData, ctxData, glErr, ctxErr, action, result} = snapshot;
    const glItems = !glErr && Array.isArray(glData?.items) ? glData.items : [];
    const ctxItems = !ctxErr && Array.isArray(ctxData?.items)
      ? ctxData.items.filter(item => item?.kind === "context_proposal")
      : [];
    const dirs = cachedAreas.directions, projs = cachedAreas.projects;
    const glCtx = {
      api, binding, refresh, revision: glData?.revision || "",
      directions: dirs, projects: projs, items: glItems,
    };
    const ctxCtx = {
      request: ctxRequest, refresh, revision: ctxData?.revision || "",
      directions: dirs, projects: projs,
      targetTitles: mergeTargetTitles(buildTargetTitlesMap(dirs, projs), ctxData?.targetTitles),
      items: ctxItems, vault: "",
    };

    const hasFilter = Boolean(glFilter.chip !== "all" || glFilter.scopeCode || glFilter.query.trim());
    const hasPendingDrafts = !glErr && Array.isArray(glData?.pendingTriageDrafts) && glData.pendingTriageDrafts.length > 0;
    const hasBacklog = !glErr && Number(glData?.proposalCounts?.backlog || 0) > 0;
    panel.hidden = !glItems.length && !ctxItems.length && !result && !ctxErr && !glErr && !hasFilter && !hasPendingDrafts && !hasBacklog;
    panel.replaceChildren(node("h2", "work-heading", uiText("Предложения: навыки и словарь")));
    if (result && !result.opId) {
      panel.append(el("p", {role: "status", className: "pref-saved"}, uiText("Изменения сохранены.")));
    }

    renderContextInboxSection(panel, ctxCtx, ctxErr ? null : ctxData, ctxErr, () => refresh());
    renderGlossaryInboxSection(panel, glCtx, glErr ? null : glData, glErr, {
      offset: glFilter.offset,
      limit: glLimit,
      filterState: glFilter,
      selectedIds,
      lastAction: action,
      lastResult: result?.opId ? result : null,
      onFilterChange: patch => {
        Object.assign(glFilter, patch);
        selectedIds = new Set();
        refresh();
      },
      onSelectionChange: nextSet => {
        selectedIds = nextSet;
        if (latestSnapshot) renderPanel(latestSnapshot);
      },
      onPage: next => {
        glFilter.offset = next;
        selectedIds = new Set();
        refresh();
      },
      onRetry: () => refresh(),
    });
  }

  async function refresh(action = "", result = null) {
    if (!panel.isConnected) return;
    const ticket = ++revision;
    if (action) selectedIds = new Set();
    try {
      const [glData, ctxData] = await Promise.all([
        glossaryProposals(buildGlossaryRequest(), api, binding).catch(error => ({_err: error})),
        ctxRequest("proposals").catch(error => ({_err: error})),
      ]);
      if (!panel.isConnected || ticket !== revision) return;
      const glErr = queueError(glData?._err);
      const ctxErr = queueError(ctxData?._err);
      const glItems = !glErr && Array.isArray(glData?.items) ? glData.items : [];
      if (!glErr && glFilter.offset > 0 && !glItems.length && Number(glData?.total) > 0) {
        glFilter.offset = Math.max(0, Math.floor((glData.total - 1) / glLimit) * glLimit);
        return refresh(action, result);
      }
      if (!glErr && (glData?.directions?.length || glData?.projects?.length)) {
        cachedAreas = {directions: glData.directions || [], projects: glData.projects || []};
      }
      latestSnapshot = {glData, ctxData, glErr, ctxErr, action, result};
      renderPanel(latestSnapshot);
    } catch (error) {
      if (!panel.isConnected || ticket !== revision) return;
      panel.hidden = false;
      panel.replaceChildren(notice(describeGlossaryError(error)), button(uiText("Повторить"), "button button-secondary", () => refresh()));
    }
  }

  await refresh();
}
