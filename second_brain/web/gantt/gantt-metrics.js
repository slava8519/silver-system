import {acceptsMetric, deliveryLine, outcomeOwner, renderOutcomeRow} from "./gantt-outcome-row.js";
import {uiText} from "../shared/i18n.js";
import {appendCaption, appendMetricFacts, metricReading, threshold} from "./metric-caption.js";
export {metricReading} from "./metric-caption.js";
import {editorDialogOpen, openEditorDialog, rememberFocus, restoreFocus} from "../shared/editor-dialog.js";
import {renderConflictAction} from "../shared/conflict.js";
import {dateLabels, dateText, timelineDates} from "./gantt-axis.js";
import {resultURL} from "./gantt-okr-values.js";

export {
  krKindClass, krTypeBadge, krWeightBadge, statusChip, resolveKrKind,
  renderMonthlyMetricBand, renderQuarterlyMetricBand, renderMetricGanttTrack,
} from "./delivery-metric-band.js";
export {readinessLabel} from "./gantt-okr-values.js";
export {outcomeOwner, renderResultOutcome} from "./gantt-outcome-row.js";

function calendarDate(point) {
  return point.due || point.baseline || point.forecast || point.completed;
}

function pointInfo(point) {
  return [point.title || point.taskId, ...["due", "baseline", "forecast", "completed"]
    .filter(field => point[field]).map(field => timelineDates[field] + " " + dateText(point[field]))].join(" · ");
}

export function renderRowMetrics(ctx, selection, body, title, lead, buildLane, progress = null) {
  deliveryLine(ctx, selection, title, lead);
  if (selection.startsWith("objective/")) {
    renderOutcomeRow(ctx, selection, body, title, buildLane, progress);
    return;
  }
  if (!selection.startsWith("result/")) return;
  const owner = outcomeOwner(ctx.plan, selection);
  const isDeadline = (owner?.krKind || owner?.outcome?.mode) === "deadline";
  for (const metric of ctx.plan.metrics || []) {
    if ((metric.resultId ? "result/" + metric.resultId : metric.ownerKey) !== selection
      || metric.resolution?.status === "cancelled"
      || (ctx.presenting && metric.excluded)) continue;
    const item = ctx.ui.button("", "gantt-metric", event => openMetric(ctx, metric, event.currentTarget));
    item.setAttribute("aria-haspopup", "dialog");
    appendCaption(ctx.ui, item, metric, title, {compact: isDeadline, draftShowMode: ctx.draftShowMode});
    lead.append(item);
  }
}

function pointEditor(ui, list, row, point, metric, openTask) {
  const {node, button} = ui;
  const line = node("div", "gantt-metric-option");
  const check = node("input");
  check.type = "checkbox";
  check.checked = Boolean(point);
  check.value = row.id;
  const label = node("label");
  const name = node("span", "", row.title || row.id);
  const date = calendarDate(row);
  const kind = row.due ? dateLabels.due : row.baseline ? timelineDates.baseline : row.forecast ? dateLabels.forecast : dateLabels.completed;
  name.append(node("small", "", date ? kind + " · " + dateText(date) : uiText("Без даты")));
  label.append(check, name);
  line.append(label);
  const input = node("input");
  if (metric.kind === "numeric") {
    input.type = "text";
    input.inputMode = "decimal";
    input.className = "gantt-metric-target";
    input.setAttribute("aria-label", uiText("Порог") + " · " + (row.title || row.id));
    input.placeholder = metric.target == null ? uiText("Порог") : uiText("Порог КР") + " " + threshold(metric, metric.target, false);
    input.value = point && !point.useTarget ? point.target : "";
    input.required = metric.target == null;
    input.disabled = !check.checked;
    check.addEventListener("change", () => { input.disabled = !check.checked; });
    line.append(input);
  }
  const jump = button(uiText("Карточка"), "gantt-action", () => openTask(row.id));
  jump.title = pointInfo(row);
  line.append(jump);
  list.append(line);
  return () => check.checked ? {taskId: row.id, target: input.value?.trim() || null} : null;
}

function appendSettings(ui, form, plan, metric, openTask) {
  const {node, option} = ui;
  const shortLabel = node("input");
  shortLabel.name = "shortLabel";
  shortLabel.maxLength = 80;
  shortLabel.value = metric.shortLabel || "";
  form.append(ui.labelled(uiText("Короткая подпись в Ганте"), shortLabel));
  const placement = node("select");
  placement.name = "owner";
  placement.append(option("result", uiText("В строке КР")), option("objective", uiText("В строке цели")));
  placement.value = metric.ownerKey.split("/")[0];
  form.append(ui.labelled(uiText("Где учитывать метрику"), placement));
  for (const candidate of placement.options) {
    const id = candidate.value === "objective" ? metric.objectiveId : metric.resultId;
    if (candidate.selected || acceptsMetric(plan, candidate.value + "/" + id)) continue;
    candidate.disabled = true;
    form.append(node("p", "gantt-form-hint", uiText("Для расчёта по метрике выберите тип «Метрика» в нужной строке.")));
  }
  const available = plan.items.filter(row => !row.missing && metric.points?.some(point => point.taskId === row.id));
  const selected = new Map((metric.points || []).map(p => [p.taskId, p]));
  const list = node("div", "gantt-metric-options");
  if (selected.size) form.append(node("h3", "", uiText("Контрольные точки")), list);
  if (selected.size) {
    list.append(node("p", "", uiText("Ранее связанные вехи остаются самостоятельными работами.")));
  }
  const editors = available.map(row => pointEditor(ui, list, row, selected.get(row.id), metric, openTask));
  for (const point of selected.values()) {
    if (point.missing) list.append(node("p", "", uiText("Карточка недоступна") + " · " + point.taskId));
  }
  return () => ({
    owner:placement.value, points:[...editors.map(read => read()).filter(Boolean), ...[...selected.values()].filter(p => !available.some(a => a.id === p.taskId))
      .map(p => ({taskId:p.taskId, target:p.useTarget ? null : p.target}))],
    ...(shortLabel.value.trim() !== (metric.shortLabel || "") ? {shortLabel:shortLabel.value.trim()} : {}),
  });
}

function openMetric(ctx, metric, trigger) {
  if (editorDialogOpen() || ctx.isBusy?.()) return;
  const {ui, plan} = ctx;
  const {node, button} = ui;
  const readOnly = ctx.closed || ctx.presenting;
  const form = node("form", "gantt-form dialog-form gantt-metric-form");
  const jump = id => dialog.requestClose(() => ctx.onChoose(id));
  form.append(node("strong", "", metricReading(metric)));
  appendMetricFacts(ui, form, metric);
  const link = resultURL(metric.resultId, plan.id, "criteria");
  if (!ctx.presenting) {
    form.append(button(uiText("Критерии и замеры"), "gantt-action", () => dialog.requestClose(() => ui.go(link))));
  }
  if (readOnly) {
    for (const point of metric.points || []) {
      if (point.excluded) continue;
      form.append(node("p", "", [threshold(metric, point.target), pointInfo(point)].join(" · ")));
    }
  }
  const changes = readOnly ? null : appendSettings(ui, form, plan, metric, jump);
  const errors = node("div");
  errors.setAttribute("role", "alert");
  const actions = node("div", "work-tools");
  const save = node("button", "button button-primary", uiText("Сохранить"));
  save.type = "submit";
  if (changes) actions.append(save);
  actions.append(button(uiText("Закрыть"), "button button-secondary", () => dialog.requestClose()));
  form.append(errors, actions);
  const dialog = openEditorDialog({title:uiText("Метрика"), context:metric.title, trigger,
    content:form, size:"compact", isBusy:() => save.disabled});
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!changes || save.disabled) return;
    const previousFocus = rememberFocus(form);
    form.inert = save.disabled = true;
    errors.replaceChildren();
    try {
      await ui.api("plan/metric", {id:plan.id, resultId:metric.resultId, criterionId:metric.id,
        ...changes(), revision:plan.revision});
      dialog.close();
      await ctx.onRefreshAfterEdit(uiText("Настройки метрики сохранены."));
    } catch (error) {
      renderConflictAction(errors, error, {
        reloadLabel:uiText("Перечитать данные"), buttonClass:"text-link",
        onReload:() => dialog.requestClose(() => ui.go(location.hash)), noticeFn:ui.notice, buttonFn:ui.button,
      });
      errors.scrollIntoView?.({block: "nearest"});
    } finally {
      form.inert = save.disabled = false;
      if (form.isConnected) restoreFocus(previousFocus, {container: form, fallback: () => errors.querySelector("button") || save});
    }
  });
}
