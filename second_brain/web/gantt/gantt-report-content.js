import {deliveryReport} from "./delivery-report.js";
import {agreedDates, appendOutcome} from "./gantt-outcomes.js";
import {uiLocale, uiText, english} from "../shared/i18n.js";
import {formatUtcDate} from "../shared/date-format.js";
import {appendGroupLabel, goalProgress} from "./gantt-board.js";
import {readinessLabel, repeatsMetricTitle, symbols} from "./gantt-okr-values.js";
import {openEditorDialog, rememberFocus, renderConflictAction, restoreFocus} from "../shared/editor-dialog.js";
import {evidence} from "./gantt-detail-facts.js";

const monthName = new Intl.DateTimeFormat(uiLocale, {timeZone: "UTC", month: "long"});

export function reportMonth(month) {
  const name = monthName.format(new Date(month + "-01T00:00:00Z"));
  return name[0].toLocaleUpperCase(uiLocale) + name.slice(1);
}

function numberText(value) {
  return String(value).replace(".", english ? "." : ",");
}

function appendReportHeading(node, heading, kind, row, draftShowMode = false) {
  const pending = !draftShowMode && row.awaitingAcceptance && !row.outcome?.completed && !row.outcome?.confirmedOnTime;
  const label = pending ? node("span", "period-pending-label") : heading;
  appendGroupLabel(node, label, kind, row.title);
  if (pending) {
    label.append(node("span", "period-acceptance", uiText("Ожидает приёмки")));
    heading.append(label);
  }
  if (draftShowMode) return;
  const classes = kind === "objective" ? "period-progress period-objective-progress" : "period-progress period-result-progress";
  const progress = goalProgress(node, row.readiness, row.hasEstimates, classes);
  if (progress) {
    if (row.readinessBasis) progress.title = readinessLabel(row.readinessBasis);
    heading.append(progress);
  }
}

export function reportReading(metric) {
  if (metric.acceptedOn) return uiText("Принято заказчиком");
  const observation = metric.measurement;
  if (metric.kind === "boolean") {
    if (typeof observation?.value !== "boolean") return "";
    return observation.value ? uiText("Да") : uiText("Нет");
  }
  const suffix = metric.unit ? (metric.unit === "%" ? "" : " ") + metric.unit : "";
  if (metric.kind === "numeric" && metric.unit !== "%" && metric.operator === ">=" &&
      /^\d+$/.test(observation?.value) && /^[1-9]\d*$/.test(metric.target)) {
    return observation.value + uiText(" из ") + metric.target + suffix;
  }
  const parts = [];
  if (observation?.value != null) parts.push(numberText(observation.value) + suffix);
  if (metric.target != null) {
    parts.push(uiText("Цель") + " " + (symbols[metric.operator] || metric.operator || "") + " " + numberText(metric.target) + suffix);
  }
  return parts.join(" · ");
}

function appendMetrics(ui, parent, row, ctx, kind) {
  const {editing, asOf, onOutcome} = ctx;
  const {node} = ui;
  const readings = node("div", "period-readings");
  if (row.outcome) appendOutcome(ui, readings, row.outcome, asOf);
  for (const metric of row.metrics || []) {
    const value = reportReading(metric);
    if (!value) continue;
    const item = node("div", "period-reading");
    const same = repeatsMetricTitle(metric, row.title);
    if (same && metric.kind === "boolean" && !metric.acceptedOn) {
      item.append(node("b", "", metric.measurement.value ? uiText("Критерий выполнен") : uiText("Критерий не выполнен")));
    } else {
      item.append(node("span", "", same ? uiText("Результат") : metric.title), node("b", "", value));
    }
    const date = metric.acceptedOn || metric.measurement?.date;
    if (date) {
      const time = node("time", "", formatUtcDate(date, date.slice(0, 4) === asOf.slice(0, 4) ? "numeric" : "short"));
      time.dateTime = date;
      time.title = formatUtcDate(date, "long");
      item.append(time);
    }
    if (editing && !metric.acceptedOn && metric.measurement?.sources?.length) item.append(evidence(ui, null, metric.measurement));
    readings.append(item);
  }
  if (editing && row.id !== "outside" && onOutcome) {
    const action = ui.button(uiText("Тип результата и срок"), "period-edit period-outcome-edit",
      () => onOutcome(kind + "/" + row.id, action));
    action.setAttribute("aria-label", uiText("Тип результата и срок") + " · " + row.title);
    action.setAttribute("aria-haspopup", "dialog");
    readings.append(action);
  }
  if (readings.children.length) parent.append(readings);
}

function editCell(ui, result, cell, trigger, onEdit, onReload = null) {
  const {node, button, labelled} = ui;
  const form = node("form", "period-form");
  const controls = [];
  const feedback = node("div", "gantt-status");
  feedback.setAttribute("role", "status");
  feedback.setAttribute("aria-live", "polite");
  for (const field of ["done", "plan"]) {
    const part = cell[field];
    if (!part) continue;
    const area = node("textarea");
    area.value = part.text;
    area.rows = 4;
    area.maxLength = 1200;
    const label = field === "done" ? uiText("Сделано") : uiText("План");
    form.append(labelled(label + (part.manual ? uiText(" · ручная правка") : ""), area));
    const reset = node("input");
    reset.type = "checkbox";
    if (part.edited) {
      const line = node("label", "period-reset");
      reset.addEventListener("change", () => { area.disabled = reset.checked; });
      line.append(reset, node("span", "", uiText("Вернуть автоматический текст")));
      form.append(line);
    }
    if (part.sources?.length) form.append(evidence(ui, null, part));
    controls.push({field, area, reset, before: part.text});
  }
  const actions = node("div", "work-tools");
  const submit = button(uiText("Сохранить"), "button button-primary");
  submit.type = "submit";
  let busy = false;
  const cancel = button(uiText("Отмена"), "button button-secondary", () => dialog.requestClose());
  actions.append(submit, cancel);
  form.append(node("p", "period-hint", uiText("Пустой текст скрывает пункт в отчёте. Ручная правка сохраняется при обновлении.")), feedback, actions);
  const dialog = openEditorDialog({
    title: reportMonth(cell.month) + " " + cell.month.slice(0, 4), context: result.title,
    content: form, trigger, initialFocus: controls[0].area, size: "compact", isBusy: () => busy,
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (busy) return;
    const changes = controls.filter(c => c.reset.checked || c.area.value !== c.before).map(c => ({
      resultId: result.id, month: cell.month, field: c.field, text: c.reset.checked ? null : c.area.value,
    }));
    if (!changes.length) { dialog.close(); return; }
    const previousFocus = rememberFocus(form);
    busy = submit.disabled = form.inert = true;
    for (const c of controls) c.area.readOnly = c.reset.disabled = true;
    try {
      const apply = await onEdit(changes);
      dialog.close();
      apply();
    } catch (error) {
      renderConflictAction(feedback, error, {
        reloadLabel: uiText("Перечитать данные"),
        buttonClass: "text-link",
        onReload: () => dialog.requestClose(() => (onReload ? onReload() : ui.go?.(location.hash))),
        noticeFn: ui.notice,
        buttonFn: ui.button,
      });
      feedback.scrollIntoView?.({block: "nearest"});
    } finally {
      busy = submit.disabled = form.inert = false;
      for (const c of controls) c.area.readOnly = c.reset.disabled = false;
      if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => feedback.querySelector("button") || submit});
    }
  });
}

function monthBox(ui, result, cell, ctx) {
  const {node, button} = ui;
  const name = reportMonth(cell.month);
  const box = node("section", "period-month");
  const heading = node("div", "period-month-head");
  heading.append(node("h4", "", name));
  if (cell.month === ctx.asOf.slice(0, 7)) box.setAttribute("aria-current", "date");
  if (ctx.editing && (cell.done || cell.plan)) {
    const edit = button(uiText("Править"), "period-edit", () => editCell(ui, result, cell, edit, ctx.onEdit, ctx.onReload));
    edit.setAttribute("aria-label", uiText("Править") + " · " + name + " · " + result.title);
    edit.dataset.month = cell.month;
    edit.dataset.result = result.id;
    heading.append(edit);
  }
  box.append(heading);
  for (const field of ["done", "plan"]) {
    const part = cell[field];
    if (!part?.text) continue;
    const fact = field === "done";
    const block = node("div", "period-entry" + (fact ? "" : " period-next"));
    block.append(node("b", "", fact ? uiText("Сделано") : uiText("План")), node("div", "", part.text));
    box.append(block);
  }
  for (const move of cell.moves || []) {
    const block = node("div", "period-entry period-move");
    const text = node("div", "", move.title);
    text.append(node("strong", "outcome-move", [agreedDates(move, ctx.asOf),
      move.inProgress && uiText("В работе")].filter(Boolean).join(" · ")));
    block.append(node("b", "", uiText("Перенос")), text);
    box.append(block);
  }
  for (const work of cell.ongoing || []) {
    const block = node("div", "period-entry period-next");
    const text = node("div", "", work.title);
    const dates = [uiText("Срок") + " " + agreedDates(work, ctx.asOf)];
    if (work.forecast && work.forecast !== work.due) dates.push(uiText("Прогноз") + " " + agreedDates({due:work.forecast}, ctx.asOf));
    text.append(node("strong", "outcome-move", dates.join(" · ")));
    block.append(node("b", "", uiText("В работе")), text);
    box.append(block);
  }
  return box;
}

function appendTransfers(ui, body, report, scope) {
  const moves = report.transfers?.filter(row => !scope || row.ownerKey?.split("/")[1] === scope
    || (row.ownerKey?.startsWith("result/") && row.objectiveId === scope));
  if (!moves?.length) return;
  const section = ui.node("section", "period-transfers");
  section.append(ui.node("h2", "", uiText("Согласованные переносы")));
  for (const {title, outcome} of moves) {
    const line = ui.node("div", "period-transfer");
    line.append(ui.node("span", "", title), ui.node("strong", "outcome-move", agreedDates(outcome, report.asOf)));
    section.append(line);
  }
  body.append(section);
}

// Folds belong to the open report, never to its data, snapshot or shared URL.
function objectiveFolds(ui, expanded) {
  const controls = [];
  const all = ui.button("", "gantt-tool period-toggle-all", () => {
    const collapse = controls.some(({id}) => expanded.has(id));
    for (const {id} of controls) {
      if (collapse) expanded.delete(id);
      else expanded.add(id);
    }
    sync();
  });
  function sync() {
    for (const {id, toggle, panel} of controls) {
      const collapsed = !expanded.has(id);
      panel.classList.toggle("is-folded", collapsed);
      toggle.setAttribute("aria-expanded", String(!collapsed));
    }
    all.textContent = controls.some(({id}) => expanded.has(id)) ? uiText("Свернуть цели") : uiText("Раскрыть цели");
  }
  function add(id, heading, panel) {
    const toggle = ui.button("", "period-objective-toggle", () => {
      if (expanded.has(id)) expanded.delete(id);
      else expanded.add(id);
      sync();
    });
    panel.id = "period-objective-" + controls.length;
    toggle.setAttribute("aria-controls", panel.id);
    controls.push({id, toggle, panel});
    heading.append(toggle);
    return toggle;
  }
  function finish(tools) {
    if (controls.length > 1) tools?.append(all);
    sync();
  }
  return {add, finish};
}

export function reportContent(ui, report, scope, editing, onEdit, {
  expanded = new Set(), tools = null, onOutcome = null, onReload = null, presenting = false, onFragments = null,
  draftShowMode = false, draftParam = null, preQuarter = false, krKind = "", orderMode = "plan", onResetKrKind = null,
} = {}) {
  const {node} = ui;
  const body = node("div", "period-body");
  body.tabIndex = 0;
  body.setAttribute("role", "region");
  body.setAttribute("aria-label", uiText("Отчёт по месяцам"));
  const ctx = {editing, onEdit, onOutcome, onReload, asOf: report.asOf, draftShowMode};
  const folds = scope ? null : objectiveFolds(ui, expanded);
  if (report.formatVersion === 2) {
    deliveryReport(ui, body, report, scope, folds, {
      ...ctx, presenting, onFragments, monthName:reportMonth,
      canEdit:!!onOutcome && !presenting && !report.snapshotId && !report.readOnly,
      draftShowMode, draftParam, preQuarter, krKind, orderMode, onResetKrKind, readinessLabel,
    });
  } else for (const objective of report.objectives) {
    const results = objective.results.filter(r => !scope || scope === objective.id || scope === r.id);
    if (scope && scope !== objective.id && !results.length) continue;
    const group = node("section", "period-objective");
    const panel = node("div", "period-objective-content");
    if (objective.id !== "outside") {
      const head = node("div", "period-objective-head");
      const title = node("h2");
      appendMetrics(ui, panel, objective, ctx, "objective");
      const label = folds && (results.length || panel.children.length) ? folds.add(objective.id, title, panel) : title;
      appendReportHeading(node, label, "objective", objective, draftShowMode);
      head.append(title);
      group.append(head);
    }
    for (const result of results) {
      const section = node("section", "period-result");
      const title = node("h3", "gantt-result");
      if (result.id === "outside") title.textContent = result.title;
      else appendReportHeading(node, title, "result", result, draftShowMode);
      const grid = node("div", "period-months");
      section.append(title);
      appendMetrics(ui, section, result, ctx, "result");
      for (const cell of result.cells) grid.append(monthBox(ui, result, cell, ctx));
      section.append(grid);
      panel.append(section);
    }
    group.append(panel);
    body.append(group);
  }
  folds?.finish(tools);
  if (report.formatVersion !== 2) appendTransfers(ui, body, report, scope);
  if (!body.children.length) body.append(node("p", "period-hint", scope ? uiText("Нет данных по выбранной цели или КР")
    : uiText("В выбранном периоде нет данных для отчёта.")));
  return body;
}
