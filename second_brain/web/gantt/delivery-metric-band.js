import {uiLocale, uiText} from "../shared/i18n.js";
import {dayOf, progressText} from "./gantt-axis.js";
import {deliveryLabel} from "./gantt-outcomes.js";
import {formatValue, threshold} from "./metric-caption.js";
import {krKindClass, krTypeBadge, krWeightBadge, resolveKrKind, statusChip} from "./kr-type-badge.js";

export {krKindClass, krTypeBadge, krWeightBadge, resolveKrKind, statusChip};

const shortMonthFmt = new Intl.DateTimeFormat(uiLocale, {month: "short", timeZone: "UTC"});

function shortMonth(month) {
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(String(month || ""))) return String(month || "");
  return shortMonthFmt.format(new Date(month + "-01T00:00:00Z")).replace(/\.$/, "");
}

function monthBounds(month) {
  const start = dayOf(month + "-01");
  if (start === null) return null;
  const d = new Date(start * 86400000);
  d.setUTCMonth(d.getUTCMonth() + 1);
  return {start, end: d.getTime() / 86400000};
}

function emptyCriteriaNotice(ui, result, ctx) {
  const box = ui.node("div", "delivery-empty-criteria");
  box.append(ui.node("span", "", uiText("Критерии не настроены")));
  if (!ctx.presenting && !ctx.readOnly && !ctx.report?.readOnly && !ctx.report?.snapshotId) {
    if (typeof ctx.onConfigureCriterion === "function") {
      box.append(ui.button(uiText("Настроить критерий"), "text-link", event => ctx.onConfigureCriterion(result, event.currentTarget)));
    } else if (typeof ctx.resultURL === "function") {
      box.append(ui.link(uiText("Настроить критерий"), ctx.resultURL(result.id, ctx.report?.id, "criteria"), "text-link"));
    }
  }
  return box;
}

function bandHeader(ui, result, kind, ctx, extraSummary = []) {
  const head = ui.node("div", "delivery-band-head");
  const titleWrap = ui.node("h3", "gantt-result");
  titleWrap.append(krTypeBadge(ui, kind, result.weight));
  const linkHref = !ctx.presenting && !ctx.report?.snapshotId && typeof ctx.resultURL === "function"
    ? ctx.resultURL(result.id, ctx.report?.id)
    : "";
  titleWrap.append(linkHref
    ? ui.link(result.title, linkHref, "delivery-band-title")
    : ui.node("span", "delivery-band-title", result.title));
  const summary = ui.node("div", "delivery-band-summary");
  if (ctx.draftShowMode) {
    summary.append(statusChip(ui, "future"));
  } else {
    for (const item of extraSummary) if (item) summary.append(item);
    if (result.readiness != null) {
      const pct = ui.node("span", "period-progress period-result-progress",
        (result.hasEstimates ? "≈" : "") + progressText(result.readiness));
      pct.title = uiText("Готовность");
      summary.append(pct);
    }
  }
  head.append(titleWrap, summary);
  return head;
}

function renderCriterionRow(ui, result, entry, crit, interactive, ctx) {
  const {node} = ui;
  const row = interactive
    ? ui.button("", "delivery-criterion-row", event => ctx.onMeasure({result, criterion: crit, month: entry.month, trigger: event.currentTarget}))
    : node("div", "delivery-criterion-row");
  if (interactive) row.setAttribute("aria-haspopup", "dialog");
  row.append(node("span", "delivery-criterion-name", crit.shortLabel || crit.title));
  const targetText = crit.target != null ? threshold(crit, crit.target) : "";
  if (targetText) row.append(node("span", "delivery-criterion-threshold", uiText("Цель ") + targetText));
  if (ctx.draftShowMode) {
    row.classList.add("is-planned-row");
    return row;
  }
  const reading = crit.measurement;
  if (reading?.source?.unavailable || entry.state === "unavailable") {
    row.append(statusChip(ui, "unavailable"));
    return row;
  }
  if (reading && reading.value != null) {
    const val = crit.ratio && reading.numerator != null && reading.denominator != null
      ? formatValue(crit, reading.value) + " (" + reading.numerator + "/" + reading.denominator + ")"
      : formatValue(crit, reading.value);
    const chipState = entry.state === "interim" ? "interim" : crit.met === true ? "met" : crit.met === false ? "missed" : "interim";
    row.append(node("b", "", val), statusChip(ui, chipState));
    if (reading.displayNote) row.append(node("span", "delivery-display-note", reading.displayNote));
  } else if (entry.state === "future" || !entry.state) {
    if (interactive) row.append(node("span", "delivery-measure-cta", uiText("+ Ввести замер")));
    else row.classList.add("is-planned-row");
  } else {
    row.append(statusChip(ui, entry.state));
    if (interactive) row.append(node("span", "delivery-measure-cta", uiText("+ Ввести замер")));
  }
  return row;
}

export function renderMonthlyMetricBand(ui, result, ctx = {}) {
  const {node} = ui;
  const card = node("section", "period-result delivery-card delivery-band-monthly kr-kind-monthly_metric");
  card.dataset.result = result.id;
  const closed = result.closedMonths || {met: 0, totalClosed: 0, totalQuarter: 3};
  const totalQ = closed.totalQuarter || 3;
  const closedBadge = node("span", "delivery-closed-months", closed.met + uiText(" из ") + totalQ + uiText(" мес."));
  closedBadge.title = uiText("Закрыто месяцев: ") + closed.totalClosed + uiText(" из ") + totalQ;
  const fallbackChip = result.readiness == null ? statusChip(ui, closed.totalClosed === 0 ? "future" : "unavailable") : null;
  card.append(bandHeader(ui, result, "monthly_metric", ctx, [closedBadge, fallbackChip]));

  const series = result.monthSeries || [];
  const hasCriteria = series.some(m => (m.criteria || []).length > 0) || (result.metrics || []).length > 0;
  if (!hasCriteria) {
    card.append(emptyCriteriaNotice(ui, result, ctx));
    return card;
  }
  const byMonth = new Map(series.map(item => [item.month, item]));
  const grid = node("div", "delivery-month-series");
  const months = ctx.report?.months?.length ? ctx.report.months : series.map(item => item.month);
  const startMonth = result.outcome?.start?.slice(0, 7)
    || series.find(item => item.state !== "inactive")?.month
    || null;
  const interactive = !ctx.draftShowMode && !ctx.presenting && !ctx.readOnly &&
    !ctx.report?.readOnly && !ctx.report?.snapshotId && typeof ctx.onMeasure === "function";
  for (const month of months) {
    const entry = byMonth.get(month) || {month, state: "future", monthScore: null, criteria: []};
    const cell = node("section", "delivery-month-cell");
    cell.dataset.month = month;
    if (month === ctx.asOf?.slice(0, 7)) cell.setAttribute("aria-current", "date");
    const cellHead = node("div", "delivery-month-cell-head");
    const monthTitle = ctx.monthName ? ctx.monthName(month) : deliveryLabel(month);
    if (entry.state === "inactive") {
      cell.classList.add("is-inactive-month");
      cellHead.append(node("h4", "", monthTitle), node("span", "delivery-month-inactive-tag", uiText("Не в периоде")));
      const note = startMonth && startMonth > month
        ? uiText("Начало: ") + (ctx.monthName ? ctx.monthName(startMonth) : deliveryLabel(startMonth))
        : uiText("Не действует в этом месяце");
      cell.append(cellHead, node("p", "delivery-month-inactive", note));
      grid.append(cell);
      continue;
    }
    cellHead.append(node("h4", "", monthTitle),
      statusChip(ui, ctx.draftShowMode ? "future" : entry.state));
    cell.append(cellHead);
    const list = node("div", "delivery-month-criteria");
    for (const crit of entry.criteria || []) {
      list.append(renderCriterionRow(ui, result, entry, crit, interactive, ctx));
    }
    cell.append(list);
    grid.append(cell);
  }
  card.append(grid);
  return card;
}

function quarterFillPercent(metric, result) {
  if (metric.measurement?.source?.unavailable || metric.measurement?.value == null) return 0;
  const val = Number(metric.measurement.value);
  const tgt = Number(metric.target);
  if (metric.unit === "%" && Number.isFinite(val)) return Math.min(100, Math.max(0, val));
  if (Number.isFinite(val) && Number.isFinite(tgt) && tgt > 0) return Math.min(100, Math.max(0, val / tgt * 100));
  return result.readiness != null && Number.isFinite(Number(result.readiness)) ? Math.min(100, Math.max(0, Number(result.readiness))) : 0;
}

export function renderQuarterlyMetricBand(ui, result, ctx = {}) {
  const {node} = ui;
  const card = node("section", "period-result delivery-card delivery-band-quarterly kr-kind-quarterly_metric");
  card.dataset.result = result.id;
  const qMetrics = (result.quarterMetrics?.length ? result.quarterMetrics : result.metrics) || [];
  const plannedChip = result.readiness == null ? statusChip(ui, "future") : null;
  card.append(bandHeader(ui, result, "quarterly_metric", ctx, [plannedChip]));
  if (!qMetrics.length) {
    card.append(emptyCriteriaNotice(ui, result, ctx));
    return card;
  }
  const wrap = node("div", "delivery-quarter-metrics");
  const interactive = !ctx.draftShowMode && !ctx.presenting && !ctx.readOnly &&
    !ctx.report?.readOnly && !ctx.report?.snapshotId && typeof ctx.onMeasure === "function";
  for (const metric of qMetrics) {
    const box = node("div", "delivery-quarter-metric");
    const values = node("div", "delivery-quarter-values");
    values.append(node("span", "delivery-criterion-name", metric.shortLabel || metric.title));
    const tgtText = metric.target != null ? threshold(metric, metric.target) : "";
    if (ctx.draftShowMode) {
      if (tgtText) values.append(node("span", "delivery-criterion-threshold", uiText("Цель ") + tgtText));
      values.append(statusChip(ui, "future"));
    } else {
      const factText = metric.measurement?.source?.unavailable ? uiText("Нет доступа")
        : metric.measurement?.value != null ? formatValue(metric, metric.measurement.value) : uiText("Нет замера");
      values.append(node("b", "", factText + (tgtText ? " / " + tgtText : "")));
      const chipState = metric.measurement?.source?.unavailable ? "unavailable"
        : metric.status === "interim" ? "interim" : metric.met === true ? "met" : metric.met === false ? "missed" : metric.status || "future";
      values.append(statusChip(ui, chipState));
      if (interactive) {
        const btn = ui.button(uiText("+ Ввести замер"), "text-link delivery-measure-cta",
          event => ctx.onMeasure({result, criterion: metric, month: ctx.activeMonth || ctx.asOf?.slice(0, 7) || ctx.report?.months?.[0], trigger: event.currentTarget}));
        btn.setAttribute("aria-haspopup", "dialog");
        values.append(btn);
      }
    }
    const track = node("div", ctx.draftShowMode ? "delivery-quarter-track is-planned" : "delivery-quarter-track");
    if (!ctx.draftShowMode) {
      const fill = node("span", "delivery-quarter-fill");
      fill.style.width = quarterFillPercent(metric, result) + "%";
      track.append(fill);
    }
    box.append(values, track);
    if (!ctx.draftShowMode && metric.measurement?.displayNote && !metric.measurement?.source?.unavailable) {
      box.append(node("span", "delivery-display-note", metric.measurement.displayNote));
    }
    if (!ctx.draftShowMode && Array.isArray(metric.trend) && metric.trend.length) {
      const points = metric.trend.map(pt => shortMonth(pt.month) + " " + formatValue(metric, pt.value)).join(" → ");
      box.append(node("div", "delivery-quarter-trend", uiText("Динамика: ") + points));
    }
    wrap.append(box);
  }
  card.append(wrap);
  return card;
}

export function renderMetricGanttTrack(ui, lane, result, period, {draftShowMode = false, months = []} = {}) {
  const kind = resolveKrKind(result);
  if (kind === "deadline" || !period || !months.length) return false;
  const winEnd = period.start + period.size;
  if (kind === "monthly_metric") {
    const startMonth = result?.outcome?.start?.slice(0, 7) || null;
    const inactive = new Set((result?.monthSeries || []).filter(m => m.state === "inactive").map(m => m.month));
    let drawn = false;
    for (const month of months) {
      if ((startMonth && month < startMonth) || inactive.has(month)) continue;
      const bounds = monthBounds(month);
      if (!bounds) continue;
      const left = Math.max(period.start, bounds.start);
      const right = Math.min(winEnd, bounds.end);
      if (right <= left) continue;
      const seg = ui.node("span", "gantt-metric-segment kr-kind-monthly_metric" + (draftShowMode ? " is-planned" : ""));
      seg.style.left = ((left - period.start) / period.size * 100) + "%";
      seg.style.width = ((right - left) / period.size * 100) + "%";
      seg.title = deliveryLabel(month);
      lane.append(seg);
      drawn = true;
    }
    return drawn;
  }
  const first = monthBounds(months[0]);
  const last = monthBounds(months[months.length - 1]);
  if (!first || !last) return false;
  const left = Math.max(period.start, first.start);
  const right = Math.min(winEnd, last.end);
  if (right <= left) return false;
  const seg = ui.node("span", "gantt-metric-segment kr-kind-quarterly_metric" + (draftShowMode ? " is-planned" : ""));
  seg.style.left = ((left - period.start) / period.size * 100) + "%";
  seg.style.width = ((right - left) / period.size * 100) + "%";
  lane.append(seg);
  return true;
}
