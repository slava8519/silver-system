import {uiText} from "../shared/i18n.js";
import {button, el, link, node, notice, pageHead} from "../shared/dom.js";
import {glossaryProposals, glossaryView} from "../shared/api.js";
import {
  buildTargetTitlesMap, describeContextError, mergeTargetTitles, mountContextPanel, renderContextProposalCard,
} from "./context-panel.js";
import {describeGlossaryError} from "./glossary-labels.js";
import {mountGlossaryPanel, renderGlossaryProposalCard} from "./glossary-panel.js";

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
  const ctxRequest = (endpoint, payload = {}) => api("personalization/context/" + endpoint, payload, binding);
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

export async function proposalInbox(view, api, binding) {
  if (globalThis.document?.querySelector?.('meta[name="brain-vault"]')?.getAttribute("data-owner") === "0") return;
  const ctxRequest = (endpoint, payload = {}) => api("personalization/context/" + endpoint, payload, binding);
  const panel = node("section", "work-panel pref-library");
  view.append(panel);
  let revision = 0;

  async function refresh(_action, result) {
    if (!panel.isConnected) return;
    const ticket = ++revision;
    try {
      const [glData, ctxData] = await Promise.all([
        glossaryProposals({}, api, binding),
        ctxRequest("proposals").catch(error => ({_err: error})),
      ]);
      if (!panel.isConnected || ticket !== revision) return;
      const glItems = Array.isArray(glData?.items) ? glData.items : [];
      const ctxItems = (Array.isArray(ctxData?.items) ? ctxData.items : []).filter(item => item?.kind === "context_proposal");
      const dirs = glData?.directions || [];
      const projs = glData?.projects || [];
      const glCtx = {
        api, binding, refresh, revision: glData?.revision || "",
        directions: dirs, projects: projs, items: [],
      };
      const ctxCtx = {
        request: ctxRequest, refresh, revision: ctxData?.revision || "",
        directions: dirs, projects: projs,
        targetTitles: mergeTargetTitles(buildTargetTitlesMap(dirs, projs), ctxData?.targetTitles),
        items: ctxItems, vault: "",
      };
      const ctxErr = ctxData?._err && (
        ctxData._err.payload?.code || ctxData._err.payload?.error
        || (ctxData._err.status !== 403 && ctxData._err.status !== 404)
      ) ? ctxData._err : null;

      panel.hidden = !glItems.length && !ctxItems.length && !result && !ctxErr;
      panel.replaceChildren(el("div", {className: "pref-bar"},
        node("h2", "work-heading", uiText("Предложения: навыки и словарь")),
        el("div", {className: "work-tools"},
          link(uiText("Ситуативные навыки"), "#personalization?section=context", "text-link"),
          link(uiText("Словарь"), "#personalization?section=glossary&status=proposed", "text-link"))));
      if (glData && !glData.enabled && glItems.length) {
        panel.append(node("p", "pref-caution", uiText("Словарь на паузе. Включите «Использовать словарь», чтобы подтверждённые термины применялись.")));
      }
      if (ctxData && !ctxData._err && !ctxData.enabled && ctxItems.length) {
        panel.append(node("p", "pref-caution", uiText("Ситуативные навыки на паузе. После принятия они не применятся, пока режим не включён.")));
      }
      if (ctxErr) panel.append(notice(describeContextError(ctxErr)));
      if (result) panel.append(el("p", {role: "status", className: "pref-saved"}, uiText("Изменения сохранены.")));
      for (const item of ctxItems) panel.append(renderContextProposalCard(ctxCtx, item));
      for (const item of glItems) panel.append(renderGlossaryProposalCard(glCtx, item));
    } catch (error) {
      if (!panel.isConnected || ticket !== revision) return;
      panel.hidden = false;
      panel.replaceChildren(notice(describeGlossaryError(error)), button(uiText("Повторить"), "button button-secondary", () => refresh()));
    }
  }

  await refresh();
}
