import {catalogSearchText, english, uiText} from "../shared/i18n.js";
import {renderPager} from "../shared/pager.js";
import {
  matchesStatusFilter, planStatusGroup,
  projectStatusSortRank, statusFilterOptions,
} from "../shared/project-status.js";
import {icon} from "../shared/icons.js";
import {
  byTitle, hasOKR, planURL, projectGroup, renderCatalogGroup, renderOldItem, renderPlanItem, renderProjectItem,
} from "./activity-items.js";
import {planEditor} from "./gantt-okr-forms.js";
import {boardURL} from "./gantt-okr-values.js";

export {projectDates} from "./activity-items.js";

const scopes = {all: uiText("Все"), projects: uiText("Проекты"), plans: uiText("Планы")};
const rank = row => projectStatusSortRank(projectGroup(row));
const projectOrder = (a, b) => rank(a) - rank(b) || byTitle(a, b);
const planOrder = (a, b) => Number(a.status === "closed") - Number(b.status === "closed") || byTitle(a, b);

function matches(row, terms) {
  const title = catalogSearchText(row.title + " " + (row.objective || ""));
  return terms.every(term => title.includes(term));
}

export function matchingPlans(plans, direction, terms) {
  return plans.flatMap(plan => {
    if (direction && !plan.directionIds.includes(direction)) return [];
    const matchingResults = terms.length ? (plan.results || []).filter(result =>
      (!direction || result.direction === direction) && matches(result, terms)) : [];
    return matchingResults.length || matches(plan, terms) ? [{...plan, matchingResults}] : [];
  });
}

export function catalogRows(scope, rows) {
  if (scope === "all") return rows;
  if (scope === "okr") return {plans: rows.plans.filter(hasOKR)};
  return {[scope]: rows[scope]};
}

function renderEmptyCatalog(ui, {terms, dir, statusValue, scope, plans, resetFilters, choose}) {
  const {node, button} = ui;
  const empty = node("p", "empty-state activity-empty");
  const filtered = terms.length || dir || statusValue;
  const symbol = {okr: "target", unassigned: "target", plans: "calendar"};
  empty.append(icon(filtered ? "search" : symbol[scope] || "project", 24));
  if (filtered) {
    empty.append(uiText("По заданным условиям ничего не найдено. "),
      button(uiText("Сбросить фильтры"), "text-link", resetFilters));
  } else if (scope === "okr") {
    empty.append(uiText("Планов с OKR пока нет."));
    if (plans.some(row => row.status !== "closed")) empty.append(" ", button(uiText("Выбрать план для OKR"), "text-link", () => choose("plans")));
  } else if (scope === "unassigned") empty.append(uiText("Ключевых результатов вне планов нет."));
  else empty.append(scope === "projects" ? uiText("В хранилище пока нет проектов.") : scope === "plans" ? uiText("Планов пока нет.") : uiText("В хранилище пока нет проектов и планов."));
  return empty;
}

function renderCatalogPager(ui, page, pages, results, onPage) {
  const {node, button} = ui;
  const change = delta => { onPage(delta); results.querySelector("h2")?.focus(); };
  return renderPager({
    showDisabled: true,
    prevDisabled: page === 1,
    nextDisabled: page === pages,
    navClass: "pager activity-pages",
    buttonClass: "button button-secondary",
    rangeClass: "pager-range",
    rangeText: uiText("Страница ") + page + uiText(" из ") + pages,
    ariaLabel: uiText("Страницы каталога"),
    onPrev: () => change(-1),
    onNext: () => change(1),
    nodeFn: node,
    buttonFn: button,
  });
}

function syncStatusSelectCounts(statusSelect, options, scope, baseProjects, basePlans, baseResults) {
  const scoped = catalogRows(scope, {projects: baseProjects, plans: basePlans, unassigned: baseResults});
  const proj = scoped.projects || [];
  const pl = scoped.plans || [];
  const res = scoped.unassigned || [];
  for (const [index, opt] of options.entries()) {
    const el = statusSelect.children[index];
    if (!el) continue;
    if (!opt.value) { el.textContent = opt.label; continue; }
    const count = proj.filter(row => matchesStatusFilter(projectGroup(row), opt.value)).length
      + pl.filter(row => matchesStatusFilter(planStatusGroup(row), opt.value)).length
      + (opt.value === "active" ? res.length : 0);
    el.textContent = count ? `${opt.label} (${count})` : opt.label;
  }
}

function buildCatalogToolbar(ui, {data, directions, params, selectedDirection, statusOptions, onChooseScope, onUpdate}) {
  const {node, button, option, labelled} = ui;
  const toolbar = node("div", "activity-toolbar");
  const tabs = node("div", "activity-scopes");
  tabs.setAttribute("role", "group"); tabs.setAttribute("aria-label", uiText("Вид записей"));
  const buttons = new Map();
  for (const [key, title] of Object.entries(scopes)) {
    const b = button(title, "activity-tab", () => onChooseScope(key)); buttons.set(key, b); tabs.append(b);
  }
  const withOKR = node("input");
  withOKR.type = "checkbox";
  withOKR.addEventListener("change", () => onChooseScope(withOKR.checked ? "okr" : "plans", withOKR));
  const okrFilter = node("label", "activity-okr-filter");
  okrFilter.append(withOKR, node("span", "", uiText("С OKR")));

  const onlyActive = node("input");
  onlyActive.type = "checkbox";
  const activeFilter = node("label", "activity-okr-filter");
  activeFilter.append(onlyActive, node("span", "", uiText("Только активные")));

  const offplan = ui.link(uiText("Гант вне планов"), "#offplan-gantt", "text-link");
  const suggestions = ui.link(uiText("Предложения"), "#offplan-gantt?tab=suggestions", "text-link");
  offplan.prepend(icon("chart", 16));
  suggestions.prepend(icon("sparkles", 16));
  const shortcuts = node("div", "activity-shortcuts");
  shortcuts.append(offplan, suggestions);
  const typeFilters = node("div", "activity-type-filters");
  typeFilters.append(tabs, okrFilter, shortcuts);

  const search = node("input");
  search.type = "search"; search.placeholder = uiText("Проект, план или результат"); search.value = params.get("q") || "";
  const direction = node("select"); direction.append(option("", uiText("Все направления")));
  for (const row of [...data.directions].sort(byTitle)) direction.append(option(row.id, row.title));
  if (directions.has(selectedDirection)) direction.value = selectedDirection;

  const statusSelect = node("select");
  statusSelect.dataset.control = "activity-status";
  for (const opt of statusOptions) statusSelect.append(option(opt.value, opt.label));
  const initialStatus = params.get("status") || "";
  if (statusOptions.some(opt => opt.value === initialStatus)) statusSelect.value = initialStatus;

  onlyActive.addEventListener("change", () => {
    statusSelect.value = onlyActive.checked ? "active" : "";
    onUpdate();
  });
  search.addEventListener("input", onUpdate);
  direction.addEventListener("change", onUpdate);
  statusSelect.addEventListener("change", onUpdate);

  const searchField = labelled(uiText("Поиск по названию"), search);
  searchField.classList.add("activity-search");
  searchField.append(icon("search", 17));
  const filters = node("div", "activity-filters");
  const reset = button(uiText("Сбросить фильтры"), "text-link activity-reset", resetFilters);
  filters.append(searchField);
  if (directions.size) filters.append(labelled(uiText("Направление"), direction));
  filters.append(labelled(uiText("Статус"), statusSelect), activeFilter, reset);
  toolbar.append(typeFilters, filters);

  function resetFilters() {
    search.value = direction.value = statusSelect.value = "";
    onUpdate();
    search.focus();
  }
  return {toolbar, buttons, withOKR, onlyActive, search, direction, statusSelect, reset, resetFilters};
}

export async function activityCatalog(ui, view, defaultScope = "all") {
  const {api, node, link, button} = ui;
  const data = await api("plan/activity");
  if (!view.isConnected) return;
  const directions = new Map(data.directions.map(item => [item.id, item.title]));
  const projects = [...data.projects].sort(projectOrder);
  const plans = [...data.plans].sort(planOrder);
  const legacy = [...data.unassignedResults].sort(byTitle);
  const [route, query] = location.hash.split("?");
  const params = new URLSearchParams(query);
  const requestedView = params.get("view");
  let scope = ["okr", "unassigned"].includes(requestedView) || Object.hasOwn(scopes, requestedView) ? requestedView : defaultScope;
  let page = Math.max(1, Number.parseInt(params.get("page"), 10) || 1);
  const statusOptions = statusFilterOptions();
  const createProject = link(uiText("Создать проект"), "#new/project", "button button-primary");
  createProject.prepend(icon("plus", 17));
  const createPlan = planEditor(ui, saved => ui.go(scope === "okr" ? boardURL(saved.id) : planURL(saved.id)));
  const helpHref = english ? "/guide?page=guide&lang=en#project-activity" : "/guide?page=guide&lang=ru#проектная-деятельность";
  const help = link(uiText("О разделе"), helpHref, "text-link activity-help-link");
  help.prepend(icon("help", 15));
  createPlan.querySelector("summary").prepend(icon("calendar", 16));
  const heading = ui.pageHead(data.name, uiText("Проекты и Гант"), createPlan, createProject);
  heading.classList.add("activity-heading");
  const hint = node("p", "muted section-hint", uiText("Проекты объединяют работы ради результата, планы собирают работы и OKR на период."));

  const description = node("div", "activity-description");
  description.append(hint, help);
  const controls = buildCatalogToolbar(ui, {
    data, directions, params, selectedDirection: params.get("direction"), statusOptions,
    onChooseScope: (value, focus) => choose(value, focus),
    onUpdate: () => update(),
  });
  const {toolbar, buttons, withOKR, onlyActive, search, direction, statusSelect, reset, resetFilters} = controls;
  const results = node("div", "activity-results");
  const announce = node("p", "okr-sr"); announce.setAttribute("role", "status");
  view.replaceChildren(heading, description, toolbar, announce, results);

  function choose(value, focus = buttons.get(value)) {
    scope = value; page = 1; draw();
    (focus || results.querySelector("h2"))?.focus({preventScroll: true});
  }
  function persist() {
    const state = new URLSearchParams();
    if (scope !== defaultScope) state.set("view", scope);
    if (direction.value) state.set("direction", direction.value);
    if (statusSelect.value) state.set("status", statusSelect.value);
    if (search.value.trim()) state.set("q", search.value.trim());
    if (scope !== "all" && page > 1) state.set("page", String(page));
    const next = route + (state.size ? "?" + state : "");
    if (next !== location.hash) history.replaceState(history.state, "", next);
  }
  function update() { page = 1; draw(); }

  function draw() {
    const dir = direction.value;
    const statusValue = statusSelect.value;
    const terms = catalogSearchText(search.value.trim()).split(/\s+/).filter(Boolean);
    const areaFilter = row => !dir || row.direction === dir;
    const baseProjects = projects.filter(row => areaFilter(row) && matches(row, terms));
    const basePlans = matchingPlans(plans, dir, terms);
    const baseResults = legacy.filter(row => areaFilter(row) && matches(row, terms));
    syncStatusSelectCounts(statusSelect, statusOptions, scope, baseProjects, basePlans, baseResults);

    const projectRows = baseProjects.filter(row => matchesStatusFilter(projectGroup(row), statusValue));
    const planRows = basePlans.filter(row => matchesStatusFilter(planStatusGroup(row), statusValue));
    const resultRows = baseResults.filter(() => !statusValue || statusValue === "active");
    const lists = catalogRows(scope, {projects: projectRows, plans: planRows, unassigned: resultRows});
    const sections = {
      projects: {title: uiText("Проекты"), render: row => renderProjectItem(ui, row), more: uiText("Все проекты")},
      plans: {title: scope === "okr" ? uiText("Планы с OKR") : uiText("Планы и периоды"), render: row => renderPlanItem(ui, scope, row), more: uiText("Все планы")},
      unassigned: {title: uiText("Результаты вне планов"), render: row => renderOldItem(ui, row), more: uiText("Все результаты вне планов")},
    };

    const activeType = scope === "okr" ? "plans" : scope === "unassigned" ? "all" : scope;
    for (const [key, b] of buttons) b.setAttribute("aria-pressed", String(activeType === key));
    withOKR.checked = scope === "okr";
    onlyActive.checked = statusValue === "active";
    createProject.href = "#new/project" + (dir ? "?" + new URLSearchParams({direction: dir}) : "");
    const total = Object.values(lists).reduce((sum, rows) => sum + rows.length, 0);
    reset.hidden = !total || !(terms.length || dir || statusValue);
    const size = 12;
    const pages = Math.max(1, Math.ceil(total / size));
    page = Math.min(page, pages);
    persist();
    announce.textContent = uiText("Записей в каталоге: ") + total;
    results.replaceChildren();
    const grid = node("div", "activity-grid");
    grid.dataset.scope = scope;
    for (const [key, rows] of Object.entries(lists)) {
      const section = sections[key];
      const preview = scope === "all";
      const entries = preview ? rows.slice(0, 3) : rows.slice((page - 1) * size, page * size);
      if (preview && key === "plans" && !entries.some(hasOKR)) {
        const firstOKR = rows.find(hasOKR);
        if (firstOKR) entries[entries.length - 1] = firstOKR;
      }
      if (!entries.length) continue;
      let more;
      if (preview && rows.length > entries.length) {
        more = button(section.more + " (" + rows.length + ")", "text-link activity-more", () => choose(key));
      }
      const box = renderCatalogGroup(node, key, section.title, entries, section.render, rows.length, more);
      box.dataset.kind = key; grid.append(box);
    }
    if (grid.children.length) results.append(grid);
    else results.append(renderEmptyCatalog(ui, {terms, dir, statusValue, scope, plans, resetFilters, choose}));
    if (scope !== "all" && pages > 1) {
      results.append(renderCatalogPager(ui, page, pages, results, delta => { page += delta; draw(); }));
    }
    if (scope === "okr" && resultRows.length) {
      const q = new URLSearchParams({view: "unassigned"});
      if (dir) q.set("direction", dir);
      if (statusValue) q.set("status", statusValue);
      if (search.value.trim()) q.set("q", search.value.trim());
      results.append(link(uiText("Все результаты вне планов (") + resultRows.length + ")", route + "?" + q, "text-link"));
    }
  }
  draw();
}
