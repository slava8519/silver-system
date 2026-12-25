import {boardURL} from "../gantt/gantt-okr-values.js";
import {environmentsURL} from "../shared/environment.js";

// A bookmark has no in-app predecessor. Return to the nearest enclosing view.
export function parentView(hash, section) {
  const [route, query] = hash.slice(1).split("?");
  const [page, id] = route.split("/");
  const params = new URLSearchParams(query);
  switch (page) {
    case "record":
      if (id && query) return "#record/" + id;
      return section === "environments" ? environmentsURL() : "#records";
    case "edit": return "#record/" + id;
    case "new":
      if (id === "analysis" && params.get("environment")) return "#record/" + encodeURIComponent(params.get("environment"));
      return id === "environment" ? environmentsURL(params.get("direction")) : "#records";
    case "environments":
      if (params.has("id")) return environmentsURL(params.get("direction"), {q:params.get("q"), page:params.get("page")});
      return query ? environmentsURL() : "#overview";
    case "records":
      return params.has("view") ? "#records" : "#overview";
    case "person": return "#people";
    case "people":
      if (params.has("team")) return "#people?view=teams";
      if (params.has("match") || params.has("offset")) {
        params.delete("match");
        params.delete("offset");
        return "#people" + (params.size ? "?" + params : "");
      }
      return query ? "#people" : "#overview";
    case "inbox": return query ? "#inbox" : "#overview";
    case "plan": return "#activity?view=plans";
    case "project-gantt": return "#activity?view=projects";
    case "offplan-gantt": return "#activity?view=projects";
    case "okr": return id && params.has("plan") ? boardURL(params.get("plan")) : "#activity?view=okr";
    case "reports":
      if (["template", "edit-template"].includes(id)) return "#reports/templates";
      if (["series-detail", "new-series"].includes(id)) return "#reports/series";
      return id || query ? "#reports" : "#overview";
    case "personalization": return query ? "#personalization" : "#overview";
    case "glossary": return "#overview";
    case "gateway": return query ? "#gateway" : environmentsURL();
    case "map": return query ? "#map" : "#overview";
    case "activity": return "#overview";
    case "overview": case "": return null;
    default: return "#overview";
  }
}

export function workspaceBack(anchor) {
  let replacing = false;
  function previousView() {
    // Navigation entries identify the actual predecessor after Back, Forward and reload.
    const nav = window.navigation;
    const url = nav?.currentEntry ? nav.entries()[nav.currentEntry.index - 1]?.url : history.state?.workspacePrevious;
    if (!url) return null;
    const previous = new URL(url);
    if (previous.origin !== location.origin || previous.pathname !== location.pathname || previous.search !== location.search) return null;
    return previous.hash || "#overview";
  }
  function update(section) {
    const target = previousView() || parentView(location.hash, section);
    anchor.hidden = !target;
    if (target) anchor.setAttribute("href", target);
  }
  function visit(event) {
    // Browsers without the Navigation API still keep a predecessor per history entry.
    if (!window.navigation?.currentEntry && !Object.hasOwn(history.state || {}, "workspacePrevious")) {
      history.replaceState({...history.state, workspacePrevious:replacing ? null : event?.oldURL || null}, "");
    }
    replacing = false;
    update();
  }
  anchor.addEventListener("click", event => {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (previousView()) history.back();
    else {
      replacing = true;
      location.replace(anchor.href);
    }
  });
  visit();
  window.addEventListener("hashchange", visit);
  window.navigation?.addEventListener("currententrychange", () => update());
  return update;
}
