import {uiLocale, uiText} from "../shared/i18n.js";
import {icon} from "../shared/icons.js";
import {formatProjectStatus, projectStatusGroup} from "../shared/project-status.js";
import {archiveStamp, timestampDateText} from "./gantt-cycle.js";
import {dateText, dayOf} from "./gantt-axis.js";
import {boardURL, resultURL} from "./gantt-okr-values.js";
import {relationshipFacts} from "./project-participation.js";

const order = new Intl.Collator(uiLocale, {numeric: true, sensitivity: "base"});
export const planURL = id => "#plan/" + encodeURIComponent(id);
const projectURL = id => "#project-gantt/" + encodeURIComponent(id);
export const byTitle = (a, b) => order.compare(a.title, b.title) || order.compare(a.id, b.id);
export const projectGroup = row => row.statusGroup || projectStatusGroup(row.status);
export const hasOKR = plan => plan.objectiveCount > 0 || plan.resultCount > 0;
const STATUS_PILL_CLASSES = {
  active: "activity-status-pill is-status-active",
  planned: "activity-status-pill is-status-planned",
  on_hold: "activity-status-pill is-status-hold",
  done: "activity-status-pill is-status-done",
  cancelled: "activity-status-pill is-status-cancelled",
};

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

function factsLine(node, ...parts) {
  const line = node("p", "activity-facts");
  for (const part of parts.filter(Boolean)) {
    line.append(typeof part === "string" ? node("span", "", part) : part);
  }
  return line;
}

function workFacts(ui, row, detail) {
  const {node, counted} = ui;
  const count = counted(row.taskCount, [uiText("работа"), uiText("работы"), uiText("работ")]);
  const complete = row.completedCount ? uiText("завершено ") + row.completedCount : "";
  const facts = factsLine(node, count, complete, detail);
  if (row.taskCount && Number.isInteger(row.completedCount) && row.completedCount > 0) {
    const meter = node("progress", "activity-completion");
    meter.max = row.taskCount;
    meter.value = row.completedCount;
    meter.setAttribute("aria-label", count + " · " + uiText("завершено ") + row.completedCount);
    facts.prepend(meter);
  } else facts.prepend(icon("list", 14));
  return facts;
}

function scheduleFacts(node, dates) {
  const line = factsLine(node, dates);
  line.prepend(icon("calendar", 14));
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
  const item = node("li", "activity-row");
  const name = node("h3"); name.append(link(title, href, "activity-name"));
  const body = node("div", "activity-row-body");
  const actions = node("div", "activity-links");
  body.append(name); item.append(body, actions);
  return {item, body, actions};
}

export function renderProjectItem(ui, row) {
  const {node, link} = ui;
  const {item, body, actions} = itemNode(node, link, row.title, projectURL(row.id));
  const statusLabel = formatProjectStatus(row.status);
  const group = projectGroup(row);
  const statusPill = statusLabel ? node("span", STATUS_PILL_CLASSES[group] || "activity-status-pill", statusLabel) : null;
  if (row.directionTitle || statusPill) body.append(factsLine(node, row.directionTitle, statusPill));
  body.append(workFacts(ui, row,
    row.okrTaskCount ? uiText("в КР: ") + row.okrTaskCount : ""));
  for (const date of projectDates(row)) body.append(scheduleFacts(node, date));
  const refs = buildActivityRelations(ui, row.plans, true);
  if (refs) body.append(refs);
  const gantt = link(uiText("Гант проекта"), projectURL(row.id), "activity-open");
  gantt.prepend(icon("chart", 14));
  actions.append(gantt, link(uiText("Карточка"), "#record/" + encodeURIComponent(row.id), "text-link"));
  return item;
}

export function renderPlanItem(ui, scope, row) {
  const {node, link, counted} = ui;
  const okr = hasOKR(row);
  const {item, body, actions} = itemNode(node, link, row.title, scope === "okr" ? boardURL(row.id) : planURL(row.id));
  if (row.status === "closed") body.append(factsLine(node, archiveStamp(row)?.text || uiText("Закрыт") + (row.closedAt ? " · " + timestampDateText(row.closedAt) : "")));
  body.append(workFacts(ui, row,
    okr ? counted(row.objectiveCount, [uiText("цель"), uiText("цели"), uiText("целей")]) + " · " + row.resultCount + uiText(" КР") : ""));
  const span = spanOf(row);
  if (span) body.append(scheduleFacts(node, uiText("Даты работ · ") + span));
  const refs = buildActivityRelations(ui, row.projects, false, row);
  if (refs) body.append(refs);
  if (row.matchingResults.length) {
    const matchesList = node("ul", "activity-relations");
    for (const result of row.matchingResults) {
      const matchItem = node("li");
      matchItem.append(link(result.title, resultURL(result.id, row.id), "text-link"));
      matchesList.append(matchItem);
    }
    body.append(matchesList);
  }
  const gantt = link(uiText("Гант плана"), planURL(row.id), scope === "okr" ? "text-link" : "activity-open");
  if (scope === "okr") {
    const open = link(uiText("Открыть OKR"), boardURL(row.id), "activity-open");
    open.prepend(icon("target", 14));
    actions.append(open, gantt);
  } else {
    gantt.prepend(icon("chart", 14));
    actions.append(gantt);
    if (okr || row.status !== "closed") actions.append(link(okr ? uiText("Открыть OKR") : uiText("Добавить цели"), boardURL(row.id), "text-link"));
  }
  return item;
}

export function renderOldItem(ui, row) {
  const {node, link} = ui;
  const {item, body, actions} = itemNode(node, link, row.title, resultURL(row.id));
  body.append(factsLine(node, row.directionTitle, row.objective));
  if (row.missingObjective) body.append(factsLine(node, uiText("Карточка цели недоступна")));
  actions.append(link(uiText("Открыть КР"), resultURL(row.id), "activity-open"));
  return item;
}

export function renderCatalogGroup(node, key, title, entries, renderItem, total, more) {
  const box = node("section", "activity-group");
  const head = node("header", "activity-group-head");
  const h = node("h2", "", title); h.tabIndex = -1;
  const symbol = key === "projects" ? "project" : key === "plans" ? "calendar" : "target";
  head.append(icon(symbol, 19), h, node("span", "activity-count", total));
  if (more) head.append(more);
  box.append(head);
  const list = node("ul", "activity-list");
  for (const item of entries) list.append(renderItem(item));
  box.append(list);
  return box;
}
