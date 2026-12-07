import {english, uiText} from "../shared/i18n.js";
import {
  MAP_PAGE_SIZE,
  pathWith,
  relationCaption,
  relationCardURL,
  relationNumber,
  relationSourceLabel,
  showMapProblem,
  showMapWarnings
} from "./relation-map-source.js";
import {
  cardAnnotation,
  mountGroupList,
  readMapOffset,
  renderDirectoryPage,
  renderFocusPage,
  renderMapNav,
  renderMapPage,
  renderMapRow,
  searchField,
  setMapOffset
} from "./relation-map-views.js";

export {relationCardURL, relationSourceLabel};

export async function mountRelationMap(view, ui) {
  const {api, params, node, link, pageHead} = ui;
  let state = new URLSearchParams(params);
  let serial = 0;
  let timer;
  const content = node("section", "rm-content");
  const panel = node("div", "work-panel rm-panel");
  const warnings = node("aside", "rm-warnings");
  warnings.hidden = true;
  const helpHref = english ? "/guide?page=guide&lang=en#relationship-map" : "/guide?page=guide&lang=ru#карта-связей";
  const help = link(uiText("О разделе"), helpHref, "text-link activity-help-link");
  const helpIcon = node("span", "about-icon", "i");
  helpIcon.setAttribute("aria-hidden", "true");
  help.prepend(helpIcon);
  const header = pageHead("", uiText("Карта связей"), help);
  const hint = node("p", "muted section-hint", uiText("Выберите карточку, чтобы увидеть её связи и открыть исходную строку Markdown."));
  const search = searchField(ui, uiText("Поиск связей и оснований на карте"), state.get("q"), true);
  view.classList.add("relation-map");
  panel.append(search.label, warnings, content);
  view.append(header, hint, panel);

  function save(next, push = false) {
    const href = pathWith("#map", next);
    if (location.hash !== href) {
      if (push) history.pushState({mapParent: location.hash}, "", href);
      else history.replaceState(history.state, "", href);
    }
    state = next;
  }

  // Native Back/Forward restores the previous query, open group and page.
  // Modified clicks keep the link's normal open-in-new-tab behavior.
  view.addEventListener("click", event => {
    const anchor = event.target.closest("a");
    if (!anchor || event.defaultPrevented || event.button !== 0 || event.metaKey ||
        event.ctrlKey || event.shiftKey || event.altKey) return;
    const target = anchor.getAttribute("href");
    if (!/^#map(?:\?|$)/.test(target) || target === location.hash) return;
    event.preventDefault();
    if (anchor.dataset.back) {
      history.back();
      return;
    }
    const oldURL = location.href;
    history.pushState({mapParent: location.hash}, "", target);
    window.dispatchEvent(new HashChangeEvent("hashchange", {oldURL, newURL: location.href}));
  });

  const apiPage = (action, fields = {}) => api("map?" + new URLSearchParams({action, limit: String(MAP_PAGE_SIZE), ...fields}));
  const changePage = value => {
    save(setMapOffset(new URLSearchParams(state), value));
    draw();
  };
  const ctx = {
    ui,
    content,
    getState: () => state,
    save,
    apiPage,
    showWarnings: result => showMapWarnings(ui, warnings, result),
    changePage,
    draw
  };

  async function draw() {
    const token = ++serial;
    const active = () => token === serial && view.isConnected;
    const query = state.get("q")?.trim(), id = state.get("id"), group = state.get("group");
    content.setAttribute("aria-busy", "true");
    try {
      const action = query ? "search" : id ? "focus" : group ? "group" : "home";
      const fields = action === "focus" ? {id} : {offset: readMapOffset(state)};
      if (query) fields.query = query;
      if (action === "group") Object.assign(fields, {group, query: state.get("filter") || ""});
      const result = await apiPage(action, fields);
      if (!active()) return;
      showMapWarnings(ui, warnings, result);
      header.querySelector(".work-vault").textContent = result.name;
      content.replaceChildren();
      renderMapNav(ui, content, state, action !== "home");
      if (action === "focus") renderFocusPage(ctx, result);
      else if (action === "home") renderDirectoryPage(ctx, result);
      else if (action === "group") {
        content.append(node("h2", "work-heading", relationCaption(result.label)));
        const holder = node("div");
        holder.setAttribute("aria-label", relationCaption(result.label));
        content.append(holder);
        mountGroupList(ctx, holder, group, null, result.total, result);
      } else {
        content.append(node("h2", "work-heading", uiText("Результаты поиска · ") + relationNumber.format(result.total)));
        const entries = node("div");
        content.append(entries);
        renderMapPage(ui, entries, result, card => renderMapRow(ui, card, cardAnnotation(card), false, true, draw), changePage, uiText("По этому запросу карточек не найдено."));
      }
    } catch (error) {
      if (active()) {
        showMapProblem(ui, content, error, draw);
        content.append(link(uiText("Все направления"), "#map", "back-link"));
      }
    } finally {
      if (active()) content.removeAttribute("aria-busy");
    }
  }

  search.field.addEventListener("input", () => {
    ++serial;
    clearTimeout(timer);
    const next = new URLSearchParams();
    if (search.field.value.trim()) next.set("q", search.field.value);
    save(next, next.has("q") && !state.has("q"));
    content.replaceChildren();
    content.setAttribute("aria-busy", "true");
    timer = setTimeout(() => { if (view.isConnected) draw(); }, 200);
  });
  await draw();
}
