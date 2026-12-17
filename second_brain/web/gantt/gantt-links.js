import {uiText} from "../shared/i18n.js";
import {dateText, shortDay, timelineDates} from "./gantt-axis.js";

function anchorPoint(rows, bounds, id, finish) {
  const tr = rows.get(id);
  if (!tr) return null;
  const fields = finish || tr.classList.contains("gantt-milestone") ? ["completed", "forecast", "due", "baseline"] : ["start", "range"];
  for (const field of fields) {
    const mark = tr.querySelector(".gantt-" + field);
    if (!mark || mark.classList.contains("cut-start")) continue;
    // A dependency can be visible while its date symbol is hidden.
    const rect = mark.parentElement.getBoundingClientRect();
    return {x: rect.left - bounds.left + rect.width * parseFloat(mark.style.left) / 100, y: rect.top - bounds.top + rect.height / 2};
  }
  return null;
}

function connectAnchor(svg, rows, bounds, from, to) {
  const a = anchorPoint(rows, bounds, from, true), b = anchorPoint(rows, bounds, to, false);
  if (!a || !b) return;
  const direction = b.y > a.y ? 1 : -1;
  const mid = (a.y + b.y) / 2, end = b.y - 8 * direction;
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", "M " + a.x + " " + (a.y + 7 * direction) + " V " + mid + " H " + b.x + " V " + end
    + " m -3 " + (-3 * direction) + " l 3 " + (3 * direction) + " l 3 " + (-3 * direction));
  svg.append(path);
}

export function drawLinks(stage, {layers, detail, selected}) {
  const sheet = stage.querySelector(".gantt-chart-sheet");
  if (!sheet) return;
  sheet.querySelector(".gantt-dependency-lines")?.remove();
  if (!layers.has("relations") || !detail?.relations || detail.relations.error) return;
  // Anchor only to recorded dates on rows visible in the current grouping and window.
  const rows = new Map([...sheet.querySelectorAll("tr[data-task]")].map(tr => [tr.dataset.task, tr]));
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "gantt-dependency-lines");
  svg.setAttribute("aria-hidden", "true");
  const bounds = sheet.getBoundingClientRect();
  for (const entry of detail.relations.predecessors) connectAnchor(svg, rows, bounds, entry.id, selected);
  for (const entry of detail.relations.successors) connectAnchor(svg, rows, bounds, selected, entry.id);
  if (svg.childElementCount) sheet.append(svg);
}

export function markSelection(ui, stage, {selected, ownerId, detail, mode, layers}) {
  const {node} = ui;
  const predecessors = new Set(detail?.relations?.predecessors?.map(item => item.id));
  const successors = new Set(detail?.relations?.successors?.map(item => item.id));
  for (const control of stage.querySelectorAll(".gantt-group-select")) {
    const active = control.dataset.selection === selected;
    control.setAttribute("aria-pressed", String(active));
    control.closest("tr").classList.toggle("is-selected", active);
  }
  for (const tr of stage.querySelectorAll("[data-task]")) {
    const active = tr.dataset.task === (ownerId || selected);
    tr.classList.toggle("is-selected", active);
    const task = tr.querySelector(".gantt-task");
    task.setAttribute("aria-pressed", String(active));
    task.querySelector(".gantt-related")?.remove();
    const relation = predecessors.has(tr.dataset.task) ? uiText("Предшественник") : successors.has(tr.dataset.task) ? uiText("Следом") : "";
    if (relation && (mode === "list" || layers.has("relations"))) task.append(node("small", "gantt-related", relation));
  }
  drawLinks(stage, {layers, detail, selected});
}

export function buildGanttLegend(ui, body, {mode, cursorVisible, cursorLabel, today, projectDue = null}) {
  const {node} = ui;
  const legend = node("div", "gantt-legend");
  legend.dataset.layer = "legend";
  if (mode !== "chart") return legend;
  const markers = [];
  if (body.querySelector('[data-layer="range"]')) markers.push(["range", uiText("Интервал и готовность")]);
  if (body.querySelector(".is-unknown")) markers.push(["unknown", uiText("Готовность не указана"), "range"]);
  if (body.querySelector(":is(.has-completion,.has-finished) .gantt-range")) markers.push(["finished", uiText("Завершено"), "range"]);
  if (body.querySelector(":is(.has-closed,.has-cancelled) .gantt-range")) markers.push(["terminal", uiText("Закрыто или отменено"), "range"]);
  if (body.querySelector(".has-overdue .gantt-range")) markers.push(["overdue", uiText("Дата прошла, завершение не записано"), "range"]);
  if (body.querySelector(".has-delay .gantt-range")) markers.push(["delay", uiText("Прогноз позже срока или базы"), "range"]);
  for (const [key, label] of Object.entries(timelineDates)) {
    if (body.querySelector(".gantt-mark.gantt-" + key)) markers.push([key, label]);
  }
  if (cursorVisible) markers.push(["now", cursorLabel + " · " + shortDay(today)]);
  if (body.querySelector(".gantt-project-deadline") && projectDue) {
    markers.push(["project-deadline", uiText("Срок проекта · ") + dateText(projectDue), "project"]);
  }
  for (const [key, label, layer = key] of markers) {
    const entry = node("span", "gantt-legend-item");
    entry.dataset.layer = layer;
    entry.append(node("i", "legend-" + key), node("span", "", label));
    legend.append(entry);
  }
  return legend;
}
