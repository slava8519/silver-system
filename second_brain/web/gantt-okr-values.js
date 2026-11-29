import {progressText} from "./gantt-axis.js";

export const boardURL = id => id ? "#okr?" + new URLSearchParams({plan: id}) : "#activity";
export function resultURL(id, plan, section) {
  const params = new URLSearchParams();
  if (plan) params.set("plan", plan);
  if (section) params.set("section", section);
  return "#okr/" + encodeURIComponent(id) + (params.size ? "?" + params : "");
}
export const planName = row => row.title + (row.status === "closed" ? " · закрыт" : "");
export const quantity = (value, unit) => String(value).replace(".", ",") + (unit ? " " + unit : "");
export const primaryOf = row => row.criteria?.find(item => item.primary);
export const symbols = {"<=": "≤", ">=": "≥", "=": "="};
export function threshold(row) {
  const primary = primaryOf(row);
  if (primary) return primary.target == null ? "—" : symbols[primary.operator] + " " + quantity(primary.target, primary.unit);
  return row.target != null ? quantity(row.target, row.unit) : "—";
}
export function reading(row) {
  const latest = primaryOf(row)?.measurement || row.measurement;
  return latest ? quantity(latest.value, primaryOf(row)?.unit || row.unit) : "—";
}
export function checks(row) {
  const all = row.criteria || [];
  return all.length ? all.filter(c => c.met === true).length + " из " + all.length : "";
}
export function checkSummary(row) {
  const criteria = row.criteria || [];
  if (!criteria.length) return "";
  const observed = criteria.filter(criterion => criterion.measurement);
  return "С проверкой · " + observed.length + " из " + criteria.length;
}
export function checkOutcome(row) {
  const observed = (row.criteria || []).filter(criterion => criterion.measurement);
  const pending = observed.filter(criterion => criterion.met == null).length;
  const parts = [];
  if (observed.length > pending) parts.push("Выполнено " + checks(row));
  if (pending) parts.push("Нужна сверка · " + pending);
  return parts.join(" · ");
}
export function readiness(progress) {
  return progressText(progress?.value);
}
const progressFormat = new Intl.NumberFormat("ru-RU", {maximumFractionDigits:2});
const shareFormat = new Intl.NumberFormat("ru-RU", {style:"percent", maximumFractionDigits:2});
const preciseShare = new Intl.NumberFormat("ru-RU", {style:"percent", maximumSignificantDigits:18});
const weightFormat = new Intl.NumberFormat("ru-RU", {style:"percent", maximumFractionDigits:4});

export function aggregateReadiness(progress) {
  return progress?.value == null ? "—" : progressFormat.format(Number(progress.value)) + "%";
}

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
    ? "Исходный вес · " + fractionPercent(base) : "";
  const precisionNote = Number(effective) > 0 && text === shareFormat.format(0)
    ? "До округления · " + preciseShare.format(effective) : "";
  return {text, baseNote, precisionNote};
}

export function contributionPoints(progress, id) {
  const value = progress?.contributions?.[id];
  return value == null ? "—" : quantity(value, "п. п.");
}
