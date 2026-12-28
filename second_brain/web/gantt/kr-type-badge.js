import {uiText} from "../shared/i18n.js";
import {icon} from "../shared/icons.js";
import {svgIcon} from "../shared/dom.js";
import {fractionPercent} from "./gantt-okr-values.js";

const KIND_CLASS = {
  monthly_metric: "kr-kind-monthly_metric",
  quarterly_metric: "kr-kind-quarterly_metric",
  deadline: "kr-kind-deadline",
};

const TONE_CLASS = {
  ok: "kr-status-chip is-tone-ok",
  danger: "kr-status-chip is-tone-danger",
  warn: "kr-status-chip is-tone-warn",
  muted: "kr-status-chip is-tone-muted",
};

function krTypeLabel(kind) {
  if (kind === "monthly_metric") return uiText("Ежемесячная метрика");
  if (kind === "quarterly_metric") return uiText("Метрика квартала");
  return uiText("Проект");
}

function krTypeIcon(kind) {
  if (kind === "monthly_metric") {
    return svgIcon(["M1.5 8h2.5l1.8-4.5 3.4 9 1.8-4.5h3.5"], 14, "ui-icon kr-type-icon");
  }
  const el = icon(kind === "quarterly_metric" ? "target" : "calendar", 14);
  el.classList?.add("kr-type-icon");
  return el;
}

export function resolveKrKind(row) {
  if (typeof row === "string" && Object.hasOwn(KIND_CLASS, row)) return row;
  if (!row || typeof row !== "object") return "deadline";
  if (Object.hasOwn(KIND_CLASS, row.krKind)) return row.krKind;
  const mode = row.outcome?.mode;
  if (Object.hasOwn(KIND_CLASS, mode)) return mode;
  const criteria = row.criteria || row.metrics || [];
  const active = criteria.filter(c => c && !c.excludedFromCalculation && c.resolution?.status !== "cancelled");
  if (active.some(c => c.period === "month" && c.mode === "every")) return "monthly_metric";
  if (mode === "metric") return "quarterly_metric";
  const hasDeadline = Boolean(row.outcome?.due || row.outcome?.dueMonth || row.outcome?.proposedMonth);
  if (!hasDeadline && (row.unit != null || active.some(c => c.kind === "numeric"))) return "quarterly_metric";
  return "deadline";
}

export function krKindClass(krOrKind) {
  const kind = resolveKrKind(krOrKind);
  return KIND_CLASS[kind] || "kr-kind-deadline";
}

export function krWeightBadge(ui, weight) {
  if (weight == null || weight === "" || !Number.isFinite(Number(weight))) return null;
  const badge = ui.node("span", "kr-weight-badge", fractionPercent(weight));
  badge.title = uiText("Вес КР в цели") + " · " + fractionPercent(weight);
  return badge;
}

export function krTypeBadge(ui, krOrKind, weight = null, {showWeight = true, showLabel = true} = {}) {
  const kind = resolveKrKind(krOrKind);
  const label = krTypeLabel(kind);
  const badge = ui.node("span", "kr-type-badge " + krKindClass(kind));
  badge.append(krTypeIcon(kind));
  if (showLabel) badge.append(ui.node("span", "", label));
  const resolvedWeight = weight ?? (typeof krOrKind === "object" ? krOrKind?.weight : null);
  const weightNode = showWeight ? krWeightBadge(ui, resolvedWeight) : null;
  if (weightNode) badge.append(weightNode);
  const aria = weightNode ? label + " · " + weightNode.textContent : label;
  badge.setAttribute("aria-label", aria);
  badge.title = aria;
  return badge;
}

function statusMeta(state) {
  switch (state) {
    case "met":
      return {tone: "ok", icon: "check", text: uiText("Выполнено"), aria: uiText("Порог выполнен")};
    case "missed":
      return {tone: "danger", icon: "x", text: uiText("Ниже порога"), aria: uiText("Порог не выполнен")};
    case "missing":
      return {tone: "danger", icon: "alert", text: uiText("Нет замера"), aria: uiText("Закрытый месяц без замера")};
    case "interim":
      return {tone: "warn", icon: "clock", text: uiText("Идёт · предварительно"), aria: uiText("Текущий месяц, предварительный замер")};
    case "unavailable":
      return {tone: "warn", icon: "lock", text: uiText("Нет доступа"), aria: uiText("Источник замера недоступен")};
    case "stale":
      return {tone: "warn", icon: "alert", text: uiText("Устарело"), aria: uiText("Данные устарели")};
    case "incompatible":
      return {tone: "warn", icon: "alert", text: uiText("Несопоставимо"), aria: uiText("Несопоставимые данные")};
    case "noBase":
      return {tone: "warn", icon: "alert", text: uiText("Нет базы"), aria: uiText("Нет базы для расчёта")};
    case "future":
    default:
      return {tone: "muted", icon: "calendar", text: uiText("Запланировано"), aria: uiText("Будущий период, ожидается замер")};
  }
}

function statusIcon(name) {
  if (name === "x") return svgIcon(["M4 4l8 8", "M12 4l-8 8"], 13, "ui-icon");
  if (name === "alert") return svgIcon(["M8 2.2L1.8 13.2h12.4L8 2.2z", "M8 6.2v3.5", "M8 11.6h.01"], 13, "ui-icon");
  return icon(name, 13);
}

export function statusChip(ui, state, {textOverride = null} = {}) {
  const meta = statusMeta(state);
  const chip = ui.node("span", TONE_CLASS[meta.tone] || "kr-status-chip is-tone-muted");
  chip.append(statusIcon(meta.icon), ui.node("span", "", textOverride || meta.text));
  chip.setAttribute("aria-label", meta.aria);
  chip.title = meta.aria;
  return chip;
}
