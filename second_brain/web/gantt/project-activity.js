import {english, uiLocale, uiText} from "../shared/i18n.js";
import {renderPager} from "../shared/pager.js";
import {archiveStamp, timestampDateText} from "./gantt-cycle.js";
import {dateText, dayOf} from "./gantt-axis.js";
import {cardLinks} from "./gantt-detail.js";
import {planEditor} from "./gantt-okr-forms.js";
import {boardURL, resultURL} from "./gantt-okr-values.js";
import {relationshipFacts} from "./project-participation.js";

const scopes = {all: uiText("Все"), projects: uiText("Проекты"), plans: uiText("Планы")};
const order = new Intl.Collator(uiLocale, {numeric: true, sensitivity: "base"});
const planURL = id => "#plan/" + encodeURIComponent(id);
const projectURL = id => "#project-gantt/" + encodeURIComponent(id);
export const catalogSearchText = value => (value || "").normalize("NFKC").toLocaleLowerCase("ru").replace(/ё/g, "е");
const byTitle = (a, b) => order.compare(a.title, b.title) || order.compare(a.id, b.id);
const planOrder = (a, b) => Number(a.status === "closed") - Number(b.status === "closed") || byTitle(a, b);
const hasOKR = plan => plan.objectiveCount > 0 || plan.resultCount > 0;

function spanOf(row) {
  if (row.start && row.end && row.start !== row.end) return dateText(row.start) + " — " + dateText(row.end);
  return row.start || row.end ? dateText(row.start || row.end) : "";
}

export function projectDates(row) {
  const dates = [];
  const due = dayOf(row.due) === null ? row.due : dateText(row.due);
  if (row.projectStart && due) dates.push(uiText("Период проекта · ") + dateText(row.projectStart) + " — " + due);
  else if (row.projectStart) dates.push(uiText("Начало проекта · ") + dateText(row.projectStart));
  else if (due) dates.push(uiText("Срок проекта · ") + due);
  const span = spanOf(row);
  if (span) dates.push(uiText("Даты работ · ") + span);
  return dates;
}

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

function factsLine(node, ...parts) {
  const line = node("p", "activity-facts");
  for (const part of parts.filter(Boolean)) line.append(node("span", "", part));
  return line;
}

function buildActivityRelations(ui, entries, fromProject, plan) {
  const {node, link, counted} = ui;
  const manage = plan && plan.status !== "closed" ? link(uiText("Выбрать проекты плана"), planURL(plan.id) + "?projects=1", "text-link") : null;
  if (!entries.length) return manage;
  const box = node("details", "activity-relations");
  box.append(node("summary", "text-link", (fromProject ? uiText("Связанные планы") : uiText("Связанные проекты")) + " · " + entries.length));
  box.addEventListener("toggle", () => {
    if (!box.open || box.querySelector("ul")) return;
    const list = node("ul");
    for (const record of [...entries].sort(byTitle)) {
      const item = node("li");
      const title = record.title || record.id;
      item.append(record.missing ? node("span", "", title) :
        link(title, fromProject ? planURL(record.id) : projectURL(record.id), "text-link"));
      if (fromProject && (record.okrTaskCount || record.contextResultCount)) {
        item.append(link("OKR", boardURL(record.id), "text-link activity-relation-okr"));
      }
      const kinds = relationshipFacts(record, counted);
      if (kinds.length) item.append(node("small", "", kinds.join(" · ")));
      list.append(item);
    }
    box.append(list);
    if (manage) box.append(manage);
  });
  return box;
}

function itemNode(node, link, title, href) {
  const item = node("li", "list-row activity-row");
  const name = node("h3"); name.append(link(title, href, "activity-name"));
  const body = node("div", "activity-row-body");
  const actions = node("div", "activity-links");
  body.append(name); item.append(body, actions);
  return {item, body, actions};
}

function renderProjectItem(ui, row) {
  const {node, link, counted} = ui;
  const workCount = n => counted(n, [uiText("работа"), uiText("работы"), uiText("работ")]);
  const {item, body, actions} = itemNode(node, link, row.title, projectURL(row.id));
  if (row.directionTitle || row.status) body.append(factsLine(node, row.directionTitle, row.status));
  body.append(factsLine(node, workCount(row.taskCount), row.completedCount ? uiText("завершено ") + row.completedCount : "",
    row.okrTaskCount ? uiText("в КР: ") + row.okrTaskCount : ""));
  for (const date of projectDates(row)) body.append(factsLine(node, date));
  const refs = buildActivityRelations(ui, row.plans, true);
  if (refs) body.append(refs);
  actions.append(link(uiText("Гант проекта"), projectURL(row.id), "activity-open"),
    link(uiText("Карточка"), "#record/" + encodeURIComponent(row.id), "text-link"));
  return item;
}

function renderPlanItem(ui, scope, row) {
  const {node, link, counted} = ui;
  const workCount = n => counted(n, [uiText("работа"), uiText("работы"), uiText("работ")]);
  const okr = hasOKR(row);
  const {item, body, actions} = itemNode(node, link, row.title, scope === "okr" ? boardURL(row.id) : planURL(row.id));
  if (row.status === "closed") body.append(factsLine(node, archiveStamp(row)?.text || uiText("Закрыт") + (row.closedAt ? " · " + timestampDateText(row.closedAt) : "")));
  body.append(factsLine(node, workCount(row.taskCount), row.completedCount ? uiText("завершено ") + row.completedCount : "",
    okr ? counted(row.objectiveCount, [uiText("цель"), uiText("цели"), uiText("целей")]) + " · " + row.resultCount + uiText(" КР") : ""));
  const span = spanOf(row);
  if (span) body.append(factsLine(node, uiText("Даты работ · ") + span));
  const refs = buildActivityRelations(ui, row.projects, false, row);
  if (refs) body.append(refs);
  if (row.matchingResults.length) {
    const matches = node("ul", "activity-relations");
    for (const result of row.matchingResults) {
      const matchItem = node("li");
      matchItem.append(link(result.title, resultURL(result.id, row.id), "text-link"));
      matches.append(matchItem);
    }
    body.append(matches);
  }
  const gantt = link(uiText("Гант плана"), planURL(row.id), scope === "okr" ? "text-link" : "activity-open");
  if (scope === "okr") actions.append(link(uiText("Открыть OKR"), boardURL(row.id), "activity-open"), gantt);
  else {
    actions.append(gantt);
    if (okr || row.status !== "closed") actions.append(link(okr ? uiText("Открыть OKR") : uiText("Добавить цели"), boardURL(row.id), "text-link"));
  }
  return item;
}

function renderOldItem(ui, row) {
  const {node, link} = ui;
  const {item, body, actions} = itemNode(node, link, row.title, resultURL(row.id));
  body.append(factsLine(node, row.directionTitle, row.objective));
  if (row.missingObjective) body.append(factsLine(node, uiText("Карточка цели недоступна")));
  actions.append(link(uiText("Открыть КР"), resultURL(row.id), "activity-open"));
  return item;
}

function renderCatalogGroup(node, title, entries, renderItem, total, more) {
  const box = node("section", "activity-group");
  const head = node("header", "activity-group-head");
  const h = node("h2", "", title); h.tabIndex = -1;
  head.append(h, node("span", "activity-count", total)); box.append(head);
  const list = node("ul", "activity-list");
  for (const item of entries) list.append(renderItem(item));
  box.append(list);
  if (more) box.append(more);
  return box;
}

function renderEmptyCatalog(ui, {terms, dir, scope, plans, search, direction, update, choose}) {
  const {node, button} = ui;
  const empty = node("p", "empty-state activity-empty");
  if (terms.length || dir) empty.append(uiText("По заданным условиям ничего не найдено. "),
    button(uiText("Сбросить поиск и направление"), "text-link", () => { search.value = ""; direction.value = ""; update(); search.focus(); }));
  else if (scope === "okr") {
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

export async function activityCatalog(ui, view, defaultScope = "all") {
  const {api, node, link, button, option, labelled} = ui;
  const data = await api("plan/activity");
  if (!view.isConnected) return;
  const directions = new Map(data.directions.map(item => [item.id, item.title]));
  const projects = [...data.projects].sort(byTitle);
  const plans = [...data.plans].sort(planOrder);
  const legacy = [...data.unassignedResults].sort(byTitle);
  const [route, query] = location.hash.split("?");
  const params = new URLSearchParams(query);
  const requestedView = params.get("view");
  let scope = ["okr", "unassigned"].includes(requestedView) || Object.hasOwn(scopes, requestedView) ? requestedView : defaultScope;
  let page = Math.max(1, Number.parseInt(params.get("page"), 10) || 1);
  const selectedDirection = params.get("direction");
  const createProject = link(uiText("Создать проект"), "#new/project", "button button-primary");
  const offplanLink = link(uiText("Гант вне планов"), "#offplan-gantt", "button button-secondary");
  const createPlan = planEditor(ui, saved => ui.go(scope === "okr" ? boardURL(saved.id) : planURL(saved.id)));
  const helpHref = english ? "/guide?page=guide&lang=en#project-activity" : "/guide?page=guide&lang=ru#проектная-деятельность";
  const help = link(uiText("О разделе"), helpHref, "text-link activity-help-link");
  const helpIcon = node("span", "about-icon", "i");
  helpIcon.setAttribute("aria-hidden", "true");
  help.prepend(helpIcon);
  const heading = ui.pageHead(data.name, uiText("Проекты и Гант"), help, offplanLink, createProject, createPlan);
  heading.classList.add("activity-heading");
  const hint = node("p", "muted section-hint", uiText("Проекты объединяют работы ради результата, планы собирают работы и OKR на период."));
  const toolbar = node("div", "activity-toolbar");
  const tabs = node("div", "activity-scopes");
  tabs.setAttribute("role", "group"); tabs.setAttribute("aria-label", uiText("Вид записей"));
  const buttons = new Map();
  for (const [key, title] of Object.entries(scopes)) {
    const b = button(title, "activity-tab", () => choose(key)); buttons.set(key, b); tabs.append(b);
  }
  const withOKR = node("input");
  withOKR.type = "checkbox";
  withOKR.addEventListener("change", () => choose(withOKR.checked ? "okr" : "plans", withOKR));
  const filter = node("label", "activity-okr-filter");
  filter.append(withOKR, node("span", "", uiText("С OKR")));
  const typeFilters = node("div", "activity-type-filters");
  typeFilters.append(tabs, filter);
  const search = node("input");
  search.type = "search"; search.placeholder = uiText("Проект, план или результат"); search.value = params.get("q") || "";
  const direction = node("select"); direction.append(option("", uiText("Все направления")));
  for (const row of [...data.directions].sort(byTitle)) direction.append(option(row.id, row.title));
  if (directions.has(selectedDirection)) direction.value = selectedDirection;
  toolbar.append(typeFilters, labelled(uiText("Поиск по названию"), search));
  if (directions.size) toolbar.append(labelled(uiText("Направление"), direction));
  const results = node("div", "activity-results");
  const announce = node("p", "okr-sr"); announce.setAttribute("role", "status");
  view.replaceChildren(heading, hint, toolbar, announce, results);

  function choose(value, focus = buttons.get(value)) {
    scope = value; page = 1; draw();
    (focus || results.querySelector("h2"))?.focus({preventScroll: true});
  }
  function persist() {
    const state = new URLSearchParams();
    if (scope !== defaultScope) state.set("view", scope);
    if (direction.value) state.set("direction", direction.value);
    if (search.value.trim()) state.set("q", search.value.trim());
    if (scope !== "all" && page > 1) state.set("page", String(page));
    const next = route + (state.size ? "?" + state : "");
    if (next !== location.hash) history.replaceState(history.state, "", next);
  }
  function update() { page = 1; draw(); }
  search.addEventListener("input", update); direction.addEventListener("change", update);

  function draw() {
    const dir = direction.value;
    const terms = catalogSearchText(search.value.trim()).split(/\s+/).filter(Boolean);
    const areaFilter = row => !dir || row.direction === dir;
    const projectRows = projects.filter(row => areaFilter(row) && matches(row, terms));
    const planRows = matchingPlans(plans, dir, terms);
    const resultRows = legacy.filter(row => areaFilter(row) && matches(row, terms));
    const lists = catalogRows(scope, {projects: projectRows, plans: planRows, unassigned: resultRows});
    const sections = {
      projects: {title: uiText("Проекты"), render: row => renderProjectItem(ui, row), more: uiText("Все проекты")},
      plans: {title: scope === "okr" ? uiText("Планы с OKR") : uiText("Планы и периоды"), render: row => renderPlanItem(ui, scope, row), more: uiText("Все планы")},
      unassigned: {title: uiText("Результаты вне планов"), render: row => renderOldItem(ui, row), more: uiText("Все результаты вне планов")}
    };

    const activeType = scope === "okr" ? "plans" : scope === "unassigned" ? "all" : scope;
    for (const [key, b] of buttons) b.setAttribute("aria-pressed", String(activeType === key));
    withOKR.checked = scope === "okr";
    createProject.href = "#new/project" + (dir ? "?" + new URLSearchParams({direction: dir}) : "");
    const total = Object.values(lists).reduce((sum, rows) => sum + rows.length, 0);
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
        more = button(section.more + " (" + rows.length + ")", "text-link activity-more pager-more", () => choose(key));
      }
      const box = renderCatalogGroup(node, section.title, entries, section.render, rows.length, more);
      box.dataset.kind = key; grid.append(box);
    }
    if (grid.children.length) results.append(grid);
    else results.append(renderEmptyCatalog(ui, {terms, dir, scope, plans, search, direction, update, choose}));
    if (scope !== "all" && pages > 1) {
      results.append(renderCatalogPager(ui, page, pages, results, delta => { page += delta; draw(); }));
    }
    if (scope === "okr" && resultRows.length) {
      const q = new URLSearchParams({view: "unassigned"});
      if (dir) q.set("direction", dir);
      if (search.value.trim()) q.set("q", search.value.trim());
      results.append(link(uiText("Все результаты вне планов (") + resultRows.length + ")", route + "?" + q, "text-link"));
    }
  }
  draw();
}
