import {english, uiLocale, uiText} from "../shared/i18n.js";
import {dateText, dayOf, progressText, todayDay} from "./gantt-axis.js";

export function observationDateText(value) {
  return dateText(value);
}

export const boardURL = id => id ? "#okr?" + new URLSearchParams({plan: id}) : "#activity";
export function resultURL(id, plan, section) {
  const params = new URLSearchParams();
  if (plan) params.set("plan", plan);
  if (section) params.set("section", section);
  return "#okr/" + encodeURIComponent(id) + (params.size ? "?" + params : "");
}
export const planName = row => row.title + (row.status === "closed" ? uiText(" · закрыт") : "");
export const quantity = (value, unit) => String(value).replace(".", english ? "." : ",") + (unit ? " " + unit : "");
export const primaryOf = row => row.criteria?.find(item => item.primary);
export const symbols = {"<=": "≤", ">=": "≥", "=": "="};
export function repeatsMetricTitle(metric, title) {
  return metric.title === title || metric.title === title?.replace(/^(?:КР|KR|Цель|Objective) [\d.]+ · /u, "");
}
export function formatCriterionThreshold(operator, target, unit, {spaced = true, kind = "numeric"} = {}) {
  if (kind === "boolean") return target === false ? uiText("Нет") : uiText("Да");
  if (target == null) return "—";
  const sym = symbols[operator] || "";
  const qty = !spaced && unit === "%" ? quantity(target) + "%" : quantity(target, unit);
  return sym ? sym + (spaced ? " " : "") + qty : qty;
}

export function formatReadingValue(entry, fallbackUnit, {kind = "numeric"} = {}) {
  if (!entry) return "—";
  if (kind === "boolean") return entry.value ? uiText("Да") : uiText("Нет");
  if (entry.value == null && entry.denominator === 0) return uiText("Нет базы для расчёта");
  if (entry.denominator === 0) return uiText("Нет базы для расчёта");
  return quantity(entry.value, entry.unit ?? fallbackUnit);
}

export function threshold(row) {
  const primary = primaryOf(row);
  if (primary) return formatCriterionThreshold(primary.operator, primary.target, primary.unit, {kind: primary.kind});
  return row.target != null ? quantity(row.target, row.unit) : "—";
}
export function reading(row) {
  const primary = primaryOf(row);
  const latest = primary?.measurement || row.measurement;
  return formatReadingValue(latest, primary?.unit || row.unit);
}
export function acceptedOn(criterion) {
  const resolution = criterion.resolution;
  if (resolution?.status !== "accepted_by_stakeholder" || criterion.excluded) return null;
  const day = dayOf(resolution.date);
  return day !== null && day <= todayDay() && resolution.source?.path && !resolution.source.unavailable ? resolution.date : null;
}
function verdict(criterion) {
  if (criterion.resolution?.status !== "accepted_by_stakeholder") return criterion.met;
  return acceptedOn(criterion) ? true : null;
}
export function checks(row) {
  const all = (row.criteria || []).filter(c => !c.excludedFromCalculation);
  return all.length ? all.filter(c => verdict(c) === true).length + uiText(" из ") + all.length : "";
}
export function checkSummary(row) {
  const criteria = (row.criteria || []).filter(c => !c.excludedFromCalculation);
  if (!criteria.length) return "";
  const observed = criteria.filter(criterion => criterion.measurement || criterion.resolution?.status === "accepted_by_stakeholder");
  return uiText("С проверкой · ") + observed.length + uiText(" из ") + criteria.length;
}
export function checkOutcome(row) {
  const active = (row.criteria || []).filter(c => !c.excludedFromCalculation);
  const cancelled = (row.criteria || []).filter(c => c.excludedFromCalculation).length;
  const accepted = active.filter(acceptedOn).length;
  const observed = active.filter(criterion => criterion.measurement || criterion.resolution?.status === "accepted_by_stakeholder");
  const pending = observed.filter(criterion => verdict(criterion) == null).length;
  const parts = [];
  if (observed.length > pending) parts.push(uiText("Выполнено ") + checks(row));
  if (accepted) parts.push(uiText("Принято заказчиком · ") + accepted);
  if (cancelled) parts.push(uiText("Отменено · ") + cancelled);
  if (pending) parts.push(uiText("Нужна сверка · ") + pending);
  return parts.join(" · ");
}
export function readiness(progress) {
  return progressText(progress?.value);
}

export function readinessLabel(basis) {
  switch (basis) {
    case "delivery": return uiText("Сдача подтверждена");
    case "metric": return uiText("Готовность по метрикам");
    case "monthlyMetricInterim": return uiText("Промежуточный расчёт по месяцам");
    case "monthlyMetricPlanned": return uiText("Запланировано по месяцам");
    case "metricPlanned": return uiText("Ожидает замера метрики");
    case "work": return uiText("Готовность по работам");
    case "results": return uiText("Готовность по КР");
    case "workEstimate": return uiText("Оценка по работам");
    case "resultsEstimate": return uiText("Оценка по КР");
    default: return uiText("Готовность");
  }
}

function shortQuarterLabel(value) {
  const m = String(value || "").trim().match(/^(?!0000)(\d{4})-(Q[1-4])$/);
  return m ? m[2] + " " + m[1] : String(value || "");
}

export function krDueSummary(row, planPeriod = "") {
  const kind = row?.krKind || row?.outcome?.mode;
  const suffix = shortQuarterLabel(planPeriod);
  if (kind === "monthly_metric") return suffix ? uiText("Ежемесячно · ") + suffix : uiText("Ежемесячно");
  if (kind === "quarterly_metric") return suffix ? uiText("Квартал · ") + suffix : uiText("Квартал");
  return "";
}

export function childrenReadiness(progress) {
  if (!progress || !("childValue" in progress || "childHasEstimates" in progress)) return progress;
  const value = "childValue" in progress ? progress.childValue : progress.value;
  return {value, hasEstimates:progress.childHasEstimates};
}
export {readiness as aggregateReadiness};
const shareFormat = new Intl.NumberFormat(uiLocale, {style:"percent", maximumFractionDigits:2});
const preciseShare = new Intl.NumberFormat(uiLocale, {style:"percent", maximumSignificantDigits:18});
const weightFormat = new Intl.NumberFormat(uiLocale, {style:"percent", maximumFractionDigits:4});

export function fractionPercent(weight) {
  if (weight == null) return "—";
  return weightFormat.format(Number(weight));
}

// One basis point is the smallest displayed share (0.01%).
const displayUnits = 10_000;

export function effectiveWeightLabels(progress) {
  const shares = Object.entries(progress?.effectiveWeights || {});
  const labels = new Map(shares.map(([id, value]) => [id, value == null ? "—" : shareFormat.format(value)]));
  if (!shares.length || shares.some(([, value]) => value == null)) return labels;
  const total = shares.reduce((sum, [, value]) => sum + Number(value), 0);
  // Only a complete distribution gets a rounding adjustment. Partial assigned
  // weights remain visible even if the sum or readiness cannot yet be computed.
  if (Math.abs(total - 1) > Number.EPSILON * shares.length) return labels;
  const parts = shares.map(([id, value]) => {
    const scaled = Number(value) * displayUnits;
    const units = Math.floor(scaled);
    return {id, units, remainder:scaled - units};
  });
  const remaining = displayUnits - parts.reduce((sum, part) => sum + part.units, 0);
  parts.sort((a, b) => b.remainder - a.remainder || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  for (const [index, part] of parts.entries()) {
    labels.set(part.id, shareFormat.format((part.units + (index < remaining ? 1 : 0)) / displayUnits));
  }
  return labels;
}

export function weightDescription(labels, progress, id, base) {
  const text = labels.get(id) ?? "—";
  const effective = progress?.effectiveWeights?.[id];
  const baseNote = base != null && (effective == null || fractionPercent(effective) !== fractionPercent(base))
    ? uiText("Исходный вес · ") + fractionPercent(base) : "";
  const precisionNote = Number(effective) > 0 && text === shareFormat.format(0)
    ? uiText("До округления · ") + preciseShare.format(effective) : "";
  return {text, baseNote, precisionNote};
}

export function contributionPoints(progress, id) {
  const value = progress?.contributions?.[id];
  return value == null ? "—" : quantity(value, uiText("п. п."));
}
