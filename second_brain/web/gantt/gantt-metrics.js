import {acceptsMetric, renderOutcomeRow} from "./gantt-outcome-row.js";
import {uiText} from "../shared/i18n.js";
import {formatUtcDate} from "../shared/date-format.js";
import {editorDialogOpen, openEditorDialog, rememberFocus, restoreFocus} from "../shared/editor-dialog.js";
import {renderConflictAction} from "../shared/conflict.js";
import {dateLabels, dateText, dayOf, isoDay, timelineDates} from "./gantt-axis.js";
import {acceptedOn, quantity, repeatsMetricTitle, resultURL, symbols} from "./gantt-okr-values.js";
import {evidence} from "./gantt-detail-facts.js";
export {readinessLabel} from "./gantt-okr-values.js";
export {outcomeOwner, renderResultOutcome} from "./gantt-outcome-row.js";

function formatValue(metric, value, withUnit = true) {
  if (metric.kind === "boolean") return value ? uiText("Да") : uiText("Нет");
  if (withUnit && metric.unit === "%") return quantity(value) + "%";
  return quantity(value, withUnit ? metric.unit : "");
}

function threshold(metric, value, withUnit = true) {
  if (metric.kind === "boolean") return uiText("Да");
  if (value == null) return "";
  return (symbols[metric.operator] || "") + formatValue(metric, value, withUnit);
}

function countReading(metric) {
  const reading = metric.measurement;
  return !reading?.source?.unavailable && !(reading?.date < metric.baseline?.date)
    && metric.kind === "numeric" && metric.unit !== "%" && metric.operator === ">="
    && /^\d+$/.test(metric.measurement?.value) && /^[1-9]\d*$/.test(metric.target);
}

// The chart shows a measured value and the date of that observation.
// Never derive a measurement from readiness or from a planned checkpoint.
export function metricReading(metric, compact = false) {
  const accepted = acceptedOn(metric);
  const pending = !accepted && !metric.excluded && metric.resolution?.status === "accepted_by_stakeholder";
  if (compact && accepted) return uiText("Принято заказчиком");
  if (compact && pending) return uiText("Требует сверки");
  const reading = metric.measurement;
  const target = threshold(metric, metric.target);
  const parts = [];
  if (reading?.source?.unavailable) parts.push(uiText("Источник недоступен"));
  else if (reading && metric.baseline && reading.date < metric.baseline.date) parts.push(uiText("Замер раньше исходной точки"));
  else if (reading) {
    parts.push(compact && countReading(metric)
      ? quantity(reading.value) + uiText(" из ") + quantity(metric.target, metric.unit) : formatValue(metric, reading.value));
  } else if (!target) parts.push(uiText("Нет замера"));
  if (target && (!reading || (!compact && metric.kind !== "boolean"))) parts.push(uiText("Цель") + " " + target);
  if (accepted) parts.push(uiText("Принято заказчиком") + " " + dateText(accepted));
  if (pending) parts.push(uiText("Требует сверки"));
  if (metric.excluded) parts.push(uiText("Вне расчёта"));
  return parts.join(" · ");
}

function calendarDate(point) {
  return point.due || point.baseline || point.forecast || point.completed;
}

function pointInfo(point) {
  return [point.title || point.taskId, ...["due", "baseline", "forecast", "completed"]
    .filter(field => point[field]).map(field => timelineDates[field] + " " + dateText(point[field]))].join(" · ");
}

function addMetricMarks(ctx, lane, metric, open) {
  const {ui, period} = ctx;
  const track = ui.node("div", "gantt-metric-track");
  const labels = [];
  const points = [...(metric.points || [])].sort((a, b) => dayOf(calendarDate(a)) - dayOf(calendarDate(b)));
  for (const point of points) {
    const date = calendarDate(point);
    const day = dayOf(date);
    if (point.excluded || day === null || day < period.start || day >= period.start + period.size) continue;
    const at = (day - period.start + .5) / period.size;
    const estimate = !point.due && !point.baseline && point.forecast;
    const value = (estimate ? "≈ " : "") + (metric.kind === "boolean" ? uiText("Цель") : threshold(metric, point.target, false));
    const previous = labels.at(-1);
    // A group must never borrow a different checkpoint's date at wider zoom levels.
    if (previous && previous.date === date) {
      previous.values.push(value);
      previous.notes.push(pointInfo(point));
    } else labels.push({at, date, values:[value], notes:[pointInfo(point)]});
  }
  for (const {at, date, values, notes} of labels) {
    const label = values.length > 3 ? values[0] + " … " + values.at(-1) : values.join(" / ");
    const mark = ui.button("", "gantt-metric-mark", open);
    mark.append(ui.node("span", "", label));
    mark.style.left = at * 100 + "%";
    const sameYear = isoDay(period.start).slice(0, 4) === isoDay(period.start + period.size - 1).slice(0, 4);
    mark.dataset.date = formatUtcDate(date, sameYear ? "numeric" : "short");
    const edge = Math.min(.25, .02 + label.length * .01);
    if (at < edge) mark.dataset.edge = "start";
    if (at > 1 - edge) mark.dataset.edge = "end";
    mark.title = [metric.title, ...notes].join("\n");
    mark.setAttribute("aria-haspopup", "dialog");
    mark.setAttribute("aria-label", metric.title + " · " + label + " · " + notes.join(" · "));
    track.append(mark);
  }
  if (labels.length) lane.append(track);
}

// Keep dated labels in a single scrollable line when the actual marks would overlap.
export function fitMetricLabels(board) {
  const narrow = board.closest(".gantt-stage")?.clientWidth <= 480;
  const tracks = [...board.querySelectorAll(".gantt-metric-track:not(.outcome-track)")];
  const dense = tracks.map(track => {
    const width = track.clientWidth;
    if (!width || narrow) return narrow;
    let right = -3;
    for (const mark of track.children) {
      const size = mark.firstElementChild.offsetWidth;
      const anchor = parseFloat(mark.style.left) * width / 100;
      const left = anchor - (mark.dataset.edge === "start" ? 0 : mark.dataset.edge === "end" ? size : size / 2);
      if (left < right + 3 || left + size > width) return true;
      right = left + size;
    }
    return false;
  });
  tracks.forEach((track, i) => track.classList.toggle("gantt-metric-dates", dense[i]));
}

function metricButton(ui, metric, label, open, period) {
  const item = ui.button("", "gantt-metric", open);
  item.dataset.criterion = metric.id;
  item.setAttribute("aria-haspopup", "dialog");
  const date = metric.resolution?.status === "accepted_by_stakeholder" ? acceptedOn(metric) : metric.measurement?.date;
  const observed = dayOf(date) !== null;
  item.title = [metric.title, metricReading(metric), observed && dateText(date), uiText("Замеры и контрольные точки")]
    .filter(Boolean).join(" · ");
  item.setAttribute("aria-label", [uiText("Метрика"), metric.shortLabel, item.title].filter(Boolean).join(" · "));
  if (metric.excluded) item.classList.add("is-excluded");
  item.append(ui.node("span", "gantt-metric-label", uiText("Метрика")));
  const repeats = !metric.shortLabel && repeatsMetricTitle(metric, label);
  if (!repeats) item.append(ui.node("span", "gantt-metric-name", metric.shortLabel || metric.title));
  const plain = repeats && metric.kind === "boolean" && typeof metric.measurement?.value === "boolean"
    && !metric.resolution && !metric.excluded && !metric.measurement.source?.unavailable;
  const reading = plain ? (metric.measurement.value ? uiText("Критерий выполнен") : uiText("Критерий не выполнен")) : metricReading(metric, true);
  item.append(ui.node("b", "", reading));
  if (metric.measurement && metric.kind === "numeric" && metric.target != null && !acceptedOn(metric) && !countReading(metric)) {
    item.append(ui.node("span", "gantt-metric-label", uiText("Цель") + " " + threshold(metric, metric.target)));
  }
  if (observed) {
    const year = date.slice(0, 4);
    const sameYear = isoDay(period.start).startsWith(year) && isoDay(period.start + period.size - 1).startsWith(year);
    const time = ui.node("time", "gantt-metric-date", formatUtcDate(date, sameYear ? "numeric" : "short"));
    time.dateTime = date;
    time.title = dateText(date);
    item.append(time);
  }
  return item;
}

export function renderRowMetrics(ctx, selection, body, label, buildLane, progress = null) {
  if (renderOutcomeRow(ctx, selection, body, label, buildLane, progress)) return;
  const {plan, ui} = ctx;
  for (const metric of plan.metrics || []) {
    if (metric.ownerKey !== selection || (ctx.presenting && metric.excluded)) continue;
    const open = event => openMetric(ctx, metric, event.currentTarget);
    const row = body.insertRow();
    row.className = "gantt-measure-row " + (selection.startsWith("objective/") ? "gantt-objective" : "gantt-result");
    row.dataset.owner = selection;
    const lead = row.insertCell();
    lead.className = "gantt-measure-lead";
    lead.colSpan = 2;
    lead.append(metricButton(ui, metric, label, open, ctx.period));
    const cell = row.insertCell();
    cell.className = "gantt-cell-track";
    if (ctx.mode === "chart") {
      const lane = buildLane();
      addMetricMarks(ctx, lane, metric, open);
      cell.append(lane);
    } else cell.colSpan = Object.keys(timelineDates).length;
  }
}

function appendMeasurements(ui, form, metric) {
  const {node} = ui;
  const history = node("details", "gantt-metric-history");
  const readings = [...(metric.history || [])].reverse();
  history.append(node("summary", "", uiText("Замеры и источники") + " · " + readings.length));
  const append = (row, label) => {
    const item = node("article");
    item.append(node("b", "", label + formatValue(metric, row.value) + " · " + dateText(row.date)));
    if (row.source?.path) item.append(evidence(ui, null, {sources:[row.source]}));
    history.append(item);
  };
  if (metric.baseline) append(metric.baseline, uiText("Исходное значение") + " · ");
  for (const row of readings) append(row, "");
  if (metric.resolution?.reason) history.append(node("p", "", metric.resolution.reason));
  if (metric.resolution?.source?.path) history.append(evidence(ui, null, {sources:[metric.resolution.source]}));
  if (readings.length || metric.baseline || metric.resolution) form.append(history);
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
  form.append(ui.labelled(uiText("Где показывать метрику"), placement));
  for (const candidate of placement.options) {
    const id = candidate.value === "objective" ? metric.objectiveId : metric.resultId;
    if (candidate.selected || acceptsMetric(plan, candidate.value + "/" + id)) continue;
    candidate.disabled = true;
    form.append(node("p", "gantt-form-hint", uiText("Чтобы переместить метрику, сначала выберите тип «Метрика» в нужной строке.")));
  }
  const taken = new Set((plan.metrics || []).filter(m => m !== metric).flatMap(m => m.points.map(p => p.taskId)));
  const available = plan.items.filter(row => row.kind === "milestone" && !row.missing && !taken.has(row.id));
  const selected = new Map((metric.points || []).map(p => [p.taskId, p]));
  const list = node("div", "gantt-metric-options");
  form.append(node("h3", "", uiText("Контрольные точки")), list);
  if (!available.length) list.append(node("p", "", uiText("Чтобы добавить точку, создайте в плане календарную веху.")));
  else {
    list.append(node("p", "", uiText("Выбранные вехи будут видны на шкале метрики. Даты и история останутся в карточках.")));
    if (metric.kind === "numeric" && metric.target != null) {
      list.append(node("p", "", uiText("Оставьте поле пустым, чтобы использовать порог КР.")));
    }
  }
  const editors = available.map(row => pointEditor(ui, list, row, selected.get(row.id), metric, openTask));
  for (const point of selected.values()) {
    if (point.missing) list.append(node("p", "", uiText("При сохранении будет снята связь с недоступной вехой") + " · " + point.taskId));
  }
  return () => ({
    owner:placement.value, points:editors.map(read => read()).filter(Boolean),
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
  appendMeasurements(ui, form, metric);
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
