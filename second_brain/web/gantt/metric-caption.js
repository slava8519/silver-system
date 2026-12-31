import {uiText, uiLocale} from "../shared/i18n.js";
import {formatLocalDateTime, formatUtcDate} from "../shared/date-format.js";
import {acceptedOn, formatCriterionThreshold, quantity, repeatsMetricTitle} from "./gantt-okr-values.js";
import {evidence} from "./gantt-detail-facts.js";
import {progressText} from "./gantt-axis.js";
import {quarterLabel} from "./gantt-outcomes.js";

const months = new Intl.DateTimeFormat(uiLocale, {timeZone:"UTC", month:"short", year:"numeric"});

function periodLabel(metric) {
  if (metric.window?.match(/^\d{4}-Q[1-4]$/)) return quarterLabel(metric.window);
  if (metric.window?.match(/^\d{4}-(0[1-9]|1[012])$/)) return months.format(new Date(metric.window + "-01T00:00:00Z"));
  if (metric.period === "test") return uiText("По итогам теста");
  if (metric.period === "check") return uiText("По итогам проверки");
  return "";
}

export function formatValue(metric, value, withUnit = true) {
  if (value == null) return uiText("Нет замера");
  if (metric.kind === "boolean") return value ? uiText("Да") : uiText("Нет");
  if (withUnit && metric.unit === "%") return quantity(value) + "%";
  return quantity(value, withUnit ? metric.unit : "");
}

export function threshold(metric, value, withUnit = true) {
  if (metric.kind === "boolean") return formatValue(metric, value ?? true);
  if (value == null) return "";
  return formatCriterionThreshold(metric.operator, value, withUnit ? metric.unit : "", {spaced: false});
}

export function metricFact(metric) {
  const reading = metric.measurement;
  if (metric.status === "unavailable" || reading?.source?.unavailable) return uiText("Источник недоступен");
  if (metric.status === "noBase") return uiText("Нет базы для расчёта");
  if (metric.status === "stale") return uiText("Нет замера") + " · " + uiText("Данные устарели");
  if (metric.status === "incompatible") return uiText("Несопоставимые данные");
  if (metric.status === "missing") return uiText("Нет замера");
  if (reading?.date < metric.baseline?.date) return uiText("Замер раньше исходной точки");
  if (metric.ratio && /[.]\d{3,}/.test(reading?.value)) {
    const compact = progressText(reading.value);
    return /^[<>]/.test(compact) ? compact : "≈" + compact;
  }
  return formatValue(metric, reading?.value);
}

export function metricReading(metric, compact = false) {
  const accepted = acceptedOn(metric) || metric.acceptedOn;
  const target = compact && metric.kind === "boolean" ? "" : threshold(metric, metric.target);
  const parts = [metricFact(metric)];
  if (target) parts.push(uiText("Цель ") + target);
  if (accepted) parts.push(uiText("Принято заказчиком") + (compact ? "" : " " + formatUtcDate(accepted, "long")));
  else if (!metric.excluded && metric.resolution?.status === "accepted_by_stakeholder") parts.push(uiText("Требует сверки"));
  if (metric.excluded) parts.push(uiText("Вне расчёта"));
  return parts.join(" · ");
}

// Both views use exactly the same observation and comparison. Reading and
// acceptance may coexist, and the number of completed tasks is unrelated.
export function appendCaption(ui, item, metric, parentTitle, {compact = false, draftShowMode = false} = {}) {
  const {node} = ui;
  item.classList.add("metric-caption");
  item.dataset.criterion = metric.id;
  item.classList.toggle("is-excluded", !!metric.excluded);
  item.classList.toggle("is-draft-caption", !!draftShowMode);
  const period = draftShowMode ? "" : periodLabel(metric);
  const heading = node("span", "gantt-metric-name", metric.shortLabel ||
    (repeatsMetricTitle(metric, parentTitle) ? uiText("Метрика") : metric.title));
  if (period) heading.append(node("span", "gantt-metric-label", " · " + period));
  if (metric.proportional) heading.append(" ", node("span", "metric-proportional", uiText("Пропорционально")));
  item.append(heading);
  const target = compact && metric.kind === "boolean" ? "" : threshold(metric, metric.target);
  if (target) item.append(node("span", "metric-threshold", uiText("Цель ") + target));
  if (draftShowMode) {
    item.title = [metric.title, target ? uiText("Цель ") + target : "", uiText("Запланировано")].filter(Boolean).join(" · ");
    item.setAttribute("aria-label", item.title);
    return;
  }
  const fact = node("b", "metric-fact", metricFact(metric));
  const date = metric.measurement?.date;
  if (date && metric.measurement.value != null && !metric.measurement.source?.unavailable) {
    const time = node("time", "gantt-metric-date", " · " + formatUtcDate(date, metric.window ? "numeric" : "short"));
    time.dateTime = date;
    time.title = formatUtcDate(date, "long");
    fact.append(time);
  }
  if (metric.measurement?.displayNote && !metric.measurement.source?.unavailable) {
    fact.append(node("small", "metric-display-note", metric.measurement.displayNote));
  }
  if (metric.status === "interim") fact.append(node("small", "", uiText("Промежуточный замер")));
  if (acceptedOn(metric) || metric.acceptedOn) fact.append(node("small", "", uiText("Принято заказчиком")));
  if (metric.excluded) fact.append(node("small", "", uiText("Вне расчёта")));
  item.append(fact);
  item.title = [metric.title, period, metricReading(metric, compact), date].filter(Boolean).join(" · ");
  item.setAttribute("aria-label", item.title);
}

function readingDetail(ui, parent, metric, row) {
  const value = row?.value;
  const bits = [];
  if (row?.date) bits.push(formatUtcDate(row.date, "long"));
  if (row?.numerator != null && row?.denominator != null) bits.push(row.numerator + " / " + row.denominator);
  if (value != null) bits.push(row.ratio || metric.ratio
    ? metricFact({ratio:true,measurement:row,unit:row.unit || "%"})
    : formatValue({...metric, unit:row.unit ?? metric.unit}, value));
  if (bits.length) parent.append(ui.node("div", "", bits.join(" · ")));
  if (row?.displayNote && !row?.source?.unavailable) {
    parent.append(ui.node("small", "metric-display-note", row.displayNote));
  }
  const sources = row?.sources || (row?.source ? [row.source] : []);
  if (sources.length) parent.append(evidence(ui, null, {sources}));
}

export function appendMetricFacts(ui, parent, metric) {
  const period = periodLabel(metric);
  const rule = metric.period === "month" ? (metric.mode === "every" ? uiText("Каждый месяц") : uiText("За один месяц")) : "";
  const extra = metric.proportional ? uiText("Пропорциональный зачёт") : "";
  if (period || rule || extra) parent.append(ui.node("p", "", [period, rule, extra].filter(Boolean).join(" · ")));
  readingDetail(ui, parent, metric, metric.measurement);
  if (metric.status === "interim") parent.append(ui.node("p", "", uiText("Промежуточный замер")));
  if (metric.period === "month" && typeof metric.confirmedMet === "boolean") {
    const window = metric.confirmedWindow || metric.window.slice(0,4) + "-Q" + Math.ceil(Number(metric.window.slice(5)) / 3);
    parent.append(ui.node("p", "", (metric.confirmedMet ? uiText("Подтверждено") : uiText("Не выполнено")) +
      " · " + periodLabel({window})));
  }
  if (metric.previous) {
    const previous = {...metric, measurement:null, resolution:null, acceptedOn:null, ...metric.previous};
    parent.append(ui.node("p", "", [uiText("Предыдущий месяц"), periodLabel(previous), metricReading(previous)].join(" · ")));
    readingDetail(ui, parent, previous, previous.measurement);
  }
  const basis = metric.targetBasis;
  if (basis?.reason || basis?.source || basis?.ownerConfirmed) {
    const line = [uiText("Порог"), threshold(metric, metric.target), basis.changedAt && formatLocalDateTime(basis.changedAt)];
    if (basis.ownerConfirmed) line.push(uiText("Подтверждено"));
    parent.append(ui.node("b", "", line.filter(Boolean).join(" · ")));
    if (basis.reason && !basis.source?.unavailable) parent.append(ui.node("p", "", basis.reason));
    if (basis.source) parent.append(evidence(ui, null, {sources:[basis.source]}));
  }
  if (metric.resolution?.reason) parent.append(ui.node("p", "", metric.resolution.reason));
  if (metric.resolution?.source?.path) parent.append(evidence(ui, null, {sources:[metric.resolution.source]}));
  const history = ui.node("details", "gantt-metric-history");
  const readings = [...(metric.history || [])].reverse();
  history.append(ui.node("summary", "", uiText("Замеры и источники") + " · " + readings.length));
  if (metric.baseline) {
    history.append(ui.node("b", "", uiText("Исходное значение")));
    readingDetail(ui, history, metric, metric.baseline);
  }
  for (const row of readings) readingDetail(ui, history, metric, row);
  if (readings.length || metric.baseline) parent.append(history);
}
