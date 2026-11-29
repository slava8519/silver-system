import {boardURL} from "./gantt-okr-values.js";

// A bookmark has no in-app predecessor. Return to the nearest enclosing view.
export function parentView(hash, compact = false) {
  const [route, query] = hash.slice(1).split("?");
  const [page, id] = route.split("/");
  const params = new URLSearchParams(query);
  switch (page) {
    case "record":
      return id && query ? "#record/" + id : "#records";
    case "edit": return "#record/" + id;
    case "new": return compact ? "#activity" : "#records";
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
    case "okr": return id && params.has("plan") ? boardURL(params.get("plan")) : "#activity?view=okr";
    case "reports":
      if (["template", "edit-template"].includes(id)) return "#reports/templates";
      if (["series-detail", "new-series"].includes(id)) return "#reports/series";
      return id || query ? "#reports" : "#overview";
    case "map-help": return "#map" + (query ? "?" + query : "");
    case "map": return query ? "#map" : "#overview";
    case "activity-help": return "#activity" + (query ? "?" + query : "");
    case "activity": return compact ? null : "#overview";
    case "overview": case "": return null;
    default: return "#overview";
  }
}

export function workspaceBack(anchor, compact) {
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
  function update() {
    const target = previousView() || parentView(location.hash, compact);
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
  window.navigation?.addEventListener("currententrychange", update);
  return update;
}
