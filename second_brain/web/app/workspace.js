import {uiText} from "../shared/i18n.js";
import {api as request} from "../shared/api.js";
import {button, counted, labelled, link, node, notice, option, pageHead, recordURL, section} from "../shared/dom.js";
import {mountWorkspaceChrome, notifySaved} from "./workspace-chrome.js";
import {overviewPage} from "./overview-page.js";
import {environmentCatalog, recordsPage} from "./records-page.js";
import {editPage, recordPage} from "./record-page.js";
import {intakeViews} from "../intake/intake.js";
import {planningView} from "../gantt/gantt.js";
import {reportsView} from "../reports/reports.js";
import {mountRelationMap} from "../map/relation-map.js";
import {systemPage} from "./system-pages.js";

function workspaceSection(page, id, isPlan) {
  if (isPlan) return "activity";
  if (page === "check" || page === "ops" || page === "drafts") return "overview";
  if (page === "person") return "people";
  if (page === "gateway" || (page === "new" && ["environment", "analysis"].includes(id))) return "environments";
  return ["new", "edit", "record"].includes(page) ? "records" : page;
}

async function renderRoute(ctx) {
  const {main, api, binding, chrome, intake, planning, reports, go, render, refreshAfterEdit, nextVersion, getPageVersion} = ctx;
  const version = nextVersion();
  if (/^#plans(?:$|\?)/.test(location.hash)) {
    const filters = new URLSearchParams(location.hash.split("?")[1]);
    if (!filters.has("view")) filters.set("view", "plans");
    history.replaceState(history.state, "", "#activity?" + filters);
  }
  if (/^#glossary(?:$|\?)/.test(location.hash)) {
    const filters = new URLSearchParams(location.hash.split("?")[1]);
    if (!filters.has("section")) filters.set("section", "glossary");
    history.replaceState(history.state, "", "#personalization?" + filters);
  }
  if (location.hash.split("?")[0] === "#ask") history.replaceState(history.state, "", "#overview");
  const raw = location.hash.slice(1) || "overview";
  const split = raw.indexOf("?");
  const route = split < 0 ? raw : raw.slice(0, split);
  const params = new URLSearchParams(split < 0 ? "" : raw.slice(split + 1));
  const [sectionName, recordId] = route.split("/");
  const page = sectionName === "records" && params.get("view") === "environments" ? "environments" : sectionName;
  const isPlan = ["activity", "okr", "project-gantt", "offplan-gantt", "plan"].includes(page);
  document.body.classList.toggle("gantt-screen", (Boolean(recordId) && (page === "plan" || page === "project-gantt")) || page === "offplan-gantt");
  chrome.closeNavigation();
  chrome.syncNav(workspaceSection(page, recordId, isPlan));
  main.classList.toggle("planning-main", isPlan);
  main.setAttribute("aria-busy", "true");
  const pageCtx = {api, go, render, refreshAfterEdit, getPageVersion, syncNav: chrome.syncNav, refreshAreas: chrome.refreshAreas};
  try {
    if (["check", "ops", "drafts", "gateway", "personalization"].includes(page)) {
      const view = node("div");
      main.replaceChildren(view);
      await systemPage(view, page, params, {api, go,
        pin: url => { if (version === getPageVersion() && location.hash === "#" + raw) history.replaceState(history.state, "", url); }});
    } else if (page === "reports") {
      const view = node("div", "reports-view");
      main.replaceChildren(view);
      await reports(view, recordId || "issues", params);
    } else if (page === "map") {
      const view = node("div", "relation-map");
      main.replaceChildren(view);
      await mountRelationMap(view, {api, params, node, link, button, pageHead, counted});
    } else if (page === "record" && (recordId || params.has("path"))) {
      main.replaceChildren();
      await recordPage(main, pageCtx, decodeURIComponent(recordId || ""), params, version);
    } else if (page === "edit" && recordId) {
      const id = decodeURIComponent(recordId);
      history.replaceState(history.state, "", recordURL(id));
      await recordPage(main, pageCtx, id, params, version, true);
    } else if (page === "new") {
      await editPage(main, pageCtx, null, recordId, params, version);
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
      if (version !== getPageVersion()) return;
      chrome.context(context);
      const view = node("div", "intake-view");
      main.replaceChildren(view);
      await intake[page](view, {params, id: decodeURIComponent(recordId || ""), vault: context.name, binding,
        directions: context.directions || []});
    } else {
      const data = await api("workspace");
      if (version !== getPageVersion()) return;
      const byId = new Map(data.records.map(r => [r.id, r]));
      const directions = data.records.filter(r => r.type === "direction");
      chrome.context({name: data.name, directions});
      main.replaceChildren();
      if (page === "environments") {
        const openRecord = (host, id) => recordPage(host, {...pageCtx, nested:true}, id, new URLSearchParams(), version);
        await environmentCatalog(main, {data, byId, directions, openRecord}, params);
        if (version === getPageVersion()) chrome.updateBack();
      } else if (page === "records") {
        await recordsPage(main, {data, byId, directions}, params);
      } else await overviewPage(main, {data, directions, api, render, binding});
    }
    if (version !== getPageVersion()) return;
    chrome.labelPage();
    const title = page === "gateway" ? uiText("Подключения") : main.querySelector(".record-head .work-title")?.textContent
      || main.querySelector("h1")?.textContent || uiText("Хранилище");
    document.title = title + uiText(" · Второй мозг");
  } catch (error) {
    if (version === getPageVersion()) {
      main.replaceChildren(notice(error.message), button(uiText("Повторить"), "button button-secondary", render));
      if (page !== "check" && page !== "gateway") main.append(link(uiText("Проверить хранилище"), "#check", "button button-secondary"));
    }
  } finally {
    if (version === getPageVersion()) main.removeAttribute("aria-busy");
  }
}

export async function mountWorkspace() {
  const main = document.getElementById("content");
  // A tab can outlive its server. Pin the vault before any page data or drafts
  // are loaded, including sidebar requests and bookmarks into a person card.
  const changed = uiText("Хранилище изменилось. Скопируйте текст и обновите страницу.");
  let binding;
  try {
    const identity = await request("planning-vault");
    if (typeof identity?.binding !== "string" || !identity.binding) throw new Error(changed);
    binding = identity.binding;
  } catch (error) {
    const retry = button(uiText("Повторить"), "button button-secondary", () => {
      retry.disabled = true;
      return mountWorkspace();
    });
    main.replaceChildren(notice(error.message), retry);
    main.removeAttribute("aria-busy");
    return;
  }
  async function api(path, payload = undefined, expected = binding, signal = undefined) {
    if (expected !== binding) throw new Error(changed);
    return request(path, payload, binding, signal);
  }
  let pageVersion = 0;
  function go(hash) {
    if (location.hash === hash) render();
    else location.hash = hash;
  }
  async function refreshAfterEdit(saved) {
    const current = location.hash;
    await render();
    if (current !== location.hash) return;
    notifySaved(main, saved);
  }
  const chrome = mountWorkspaceChrome(main, {api, go, render});
  const intake = intakeViews({node, link, button, option, section, labelled, notice, api, go, counted, pageHead, recordURL});
  const planning = planningView({node, link, button, option, labelled, notice, api, go, counted, pageHead});
  const reports = reportsView({node, link, button, option, labelled, notice, api, go, counted, pageHead, refreshAfterEdit});
  const ctx = {
    main, api, binding, chrome, intake, planning, reports, go, render, refreshAfterEdit,
    nextVersion: () => ++pageVersion,
    getPageVersion: () => pageVersion
  };
  function render() {
    return renderRoute(ctx);
  }
  return render();
}

if (typeof document !== "undefined" && document.getElementById?.("content") && document.querySelector?.(".section-picker") && !document.querySelector?.('script[type="module"][src$="/workspace.js"]')) {
  mountWorkspace();
}
