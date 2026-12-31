import {uiText} from "../shared/i18n.js";
import {
  dateRangeText, dateText, dayOf, intervalEnd, progressText, progressValue,
  scheduleMarks, timelineDates, visibleFill,
} from "./gantt-axis.js";

export function selectionParams(key, scope, group = false) {
  const params = new URLSearchParams();
  if (key) params.set(group ? "row" : "task", key);
  if (scope) params.set("okr", scope);
  return params;
}

export function recordedSpan(rows) {
  let start, end;
  for (const row of rows) {
    for (const field of Object.keys(timelineDates)) {
      const date = row[field];
      if ((row.kind === "milestone" && field === "start") || dayOf(date) === null) continue;
      if (!start || date < start) start = date;
      if (!end || date > end) end = date;
    }
  }
  return start ? {start, end} : null;
}

// Group journals use stable plan-local keys, including buckets without an assigned project or direction.
export function describeRow(plan, key) {
  if (!key?.includes("/")) return null;
  if (key === (plan.scope === "project" ? "project/" : "plan/") + plan.id) {
    const project = plan.scope === "project";
    return {kind:project ? "project" : "plan", id:plan.id, label:project ? uiText("Проект") : uiText("План"), title:plan.title,
      rows:plan.items, progress:plan.progress};
  }
  const tree = plan.tree || [];
  const entry = tree.find(node => node.key === key && ["objective", "result"].includes(node.kind));
  if (entry) {
    const branch = new Set([key]), members = new Set();
    for (const child of tree) {
      if (!branch.has(child.parentKey)) continue;
      branch.add(child.key);
      if (child.kind === "task" && !child.contextOnly) members.add(child.id);
    }
    const goal = entry.kind === "objective";
    return {kind:goal ? "objective" : "key_result", id:entry.id, label:goal ? uiText("Цель") : uiText("КР"),
      title:entry.title, exclusion:entry.exclusion, progress:{value:entry.readiness, hasEstimates:entry.hasEstimates,
        ...(entry.readinessBasis ? {readinessBasis:entry.readinessBasis, awaitingAcceptance:entry.awaitingAcceptance,
          childValue:entry.childValue, childHasEstimates:entry.childHasEstimates} : {})},
      rows:plan.items.filter(row => members.has(row.id))};
  }
  if (key === "group/outside") {
    if (!tree.some(node => node.key === "outside")) return null;
    const ids = new Set(tree.filter(node => node.kind === "task" && !node.resultId && !node.contextOnly).map(node => node.id));
    return {kind:"group", id:"outside", label:uiText("Группа плана"), title:uiText("Другие работы плана"),
      exclusion:plan.exclusions?.find(item => item.kind === "group" && item.id === "outside"),
      rows:plan.items.filter(row => ids.has(row.id))};
  }
  const match = /^group\/(direction|project)\/(.*)$/.exec(key);
  if (!match || plan.scope === "project") return null;
  const [, field, id] = match;
  const rows = plan.items.filter(row => (row[field] || "") === id);
  if (!rows.length) return null;
  return {kind:"group", id:field + "/" + id, label:uiText("Группа плана"),
    exclusion:plan.exclusions?.find(item => item.kind === "group" && item.id === field + "/" + id),
    title:rows[0][field + "Title"] || (field === "project" ? uiText("Без проекта") : uiText("Без направления")), rows};
}

export function handleTimelineKeydown(container, event, {onSelect, onToggle}) {
  const current = event.target.closest?.("[data-selection]");
  if (!current) return;
  if (event.key === "ArrowUp" || event.key === "ArrowDown") {
    const controls = [...container.querySelectorAll("[data-selection]")];
    const next = controls[controls.indexOf(current) + (event.key === "ArrowDown" ? 1 : -1)];
    event.preventDefault();
    if (next) { next.focus(); onSelect?.(next.dataset.selection); }
    return;
  }
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    onToggle?.(current, event);
  }
}

export function makeFoldToggle(ui, {key, label, collapsed, className = "gantt-group-toggle", onToggle}) {
  const toggle = ui.button("", className, onToggle);
  toggle.dataset.group = key;
  toggle.setAttribute("aria-expanded", String(!collapsed));
  toggle.setAttribute("aria-label", (collapsed ? uiText("Раскрыть ") : uiText("Свернуть ")) + label);
  toggle.append(ui.node("span", "gantt-disclosure", collapsed ? "▸" : "▾"));
  return toggle;
}

export function renderPercentCell(ui, tr, value, {
  estimated = false, context = "", draftShowMode = false, planned = false,
  onEdit = null, taskId = null, taskTitle = "", entryKey = null,
} = {}) {
  const cell = tr.insertCell();
  cell.className = "gantt-percent";
  if (draftShowMode) {
    cell.textContent = planned ? uiText("Запланировано") : "—";
    if (planned) cell.classList.add("is-planned");
    cell.setAttribute("aria-label", cell.textContent);
    return cell;
  }
  const known = progressValue(value) !== null;
  const text = known ? (estimated ? "≈" : "") + progressText(value) : "—";
  const descriptor = known ? (estimated ? uiText("Оценка готовности") : uiText("Готовность")) + " " + progressText(value) : uiText("Готовность не записана");
  cell.title = descriptor + (context ? " · " + context : "");
  if (onEdit && taskId) {
    const edit = ui.button(known ? text : uiText("Указать"), "gantt-percent-edit", event => onEdit(event.currentTarget));
    edit.dataset.readinessTask = taskId;
    if (entryKey) edit.dataset.entryKey = entryKey;
    edit.title = cell.title + uiText(" · изменить");
    edit.setAttribute("aria-label", uiText("Изменить готовность · ") + taskTitle + " · " + descriptor);
    cell.append(edit);
  } else {
    cell.textContent = text;
    cell.setAttribute("aria-label", cell.title);
  }
  return cell;
}

export function renderProgressBand(ui, period, className, left, right, start, end, value, draftShowMode = false) {
  const band = ui.node("span", "gantt-mark " + className);
  band.dataset.layer = "range";
  band.style.left = left * 100 + "%";
  band.style.width = (right - left) * 100 + "%";
  if (draftShowMode) {
    band.classList.add("is-planned");
    return band;
  }
  const filled = visibleFill(start, end, period, value);
  if (filled === null) band.classList.add("is-unknown");
  else {
    const fill = ui.node("span", "gantt-fill");
    fill.style.width = filled + "%";
    band.append(fill);
  }
  return band;
}

export function appendSpanBand(ui, lane, period, startVal, endVal, value = null, {planned = false, draftShowMode = false} = {}) {
  const s = dayOf(startVal), e = dayOf(endVal);
  if (s === null || e === null) return null;
  const visStart = Math.max(period.start, s), visEnd = Math.min(period.start + period.size, e + 1);
  lane.title = (planned ? "" : uiText("Диапазон известных дат работ · ")) + dateRangeText(startVal, endVal);
  if (visEnd <= visStart) return null;
  const band = renderProgressBand(
    ui, period, "gantt-tree-span",
    (visStart - period.start) / period.size, (visEnd - period.start) / period.size,
    startVal, endVal, value, draftShowMode,
  );
  if (planned) {
    band.classList.add("gantt-range", "gantt-result-range");
    band.classList.toggle("cut-start", s < period.start);
    band.classList.toggle("cut-end", e >= period.start + period.size);
  }
  lane.append(band);
  return band;
}

export function appendScheduleMarks(ui, lane, row, period, value, {standaloneStartLayer = "range", draftShowMode = false, onDrag = null} = {}) {
  const {node} = ui;
  const signs = {
    earlier: uiText("← Раньше"), later: uiText("Позже →"), outside: uiText("За пределами окна"),
    undated: uiText("Без дат"), invalid: uiText("Проверить даты"),
  };
  const marks = scheduleMarks(row, period);
  const range = marks.find(mark => mark.kind === "range");
  if (range && !range.before) marks.push({kind: "start", at: range.at + 0.5 / period.size});
  const soleStart = marks.length === 1 && marks[0].kind === "start";
  for (const mark of marks) {
    const symbol = mark.kind === "range"
      ? renderProgressBand(ui, period, "gantt-range", mark.at, mark.end, row.start, intervalEnd(row), value, draftShowMode)
      : node("span", "gantt-mark gantt-" + mark.kind, signs[mark.kind]);
    symbol.dataset.layer = soleStart ? standaloneStartLayer : signs[mark.kind] ? "notes" : mark.kind;
    if (mark.at !== undefined) symbol.style.left = mark.at * 100 + "%";
    if (timelineDates[mark.kind]) symbol.title = timelineDates[mark.kind] + " · " + dateText(row[mark.kind]);
    if (mark.kind === "range") {
      symbol.classList.toggle("cut-start", mark.before);
      symbol.classList.toggle("cut-end", mark.after);
    }
    lane.append(symbol);
    if (onDrag && (mark.kind === "due" || mark.kind === "forecast")) {
      const grip = node("span", "gantt-grip grip-" + mark.kind);
      grip.dataset.layer = mark.kind;
      grip.title = symbol.title + uiText(" · перетащить");
      grip.style.left = symbol.style.left;
      grip.addEventListener("pointerdown", event => onDrag(event, grip, mark.kind));
      lane.append(grip);
    }
  }
}
