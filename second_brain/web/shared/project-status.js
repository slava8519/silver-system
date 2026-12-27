import {uiText} from "./i18n.js";

const CANONICAL_STATUS_GROUPS = Object.freeze({
  active: "active",
  planned: "planned",
  on_hold: "on_hold",
  done: "done",
  cancelled: "cancelled",
  unknown: "unknown",
});

const SORT_RANK = Object.freeze({
  active: 0,
  planned: 1,
  on_hold: 2,
  unknown: 3,
  done: 4,
  cancelled: 5,
});

export function projectStatusGroup(status) {
  if (typeof status !== "string") return "active";
  const text = status.trim();
  if (!text) return "active";
  const key = text.toLowerCase();
  return Object.hasOwn(CANONICAL_STATUS_GROUPS, key) ? CANONICAL_STATUS_GROUPS[key] : "unknown";
}

export function planStatusGroup(plan) {
  return plan?.status === "closed" ? "closed" : "active";
}

export function projectStatusSortRank(status) {
  const group = Object.hasOwn(SORT_RANK, status) ? status : projectStatusGroup(status);
  return SORT_RANK[group];
}

export function matchesStatusFilter(group, filterValue) {
  if (!filterValue) return true;
  if (filterValue === "closed") {
    return group === "closed" || group === "done" || group === "cancelled";
  }
  return group === filterValue;
}

export function formatProjectStatus(status) {
  if (typeof status !== "string") return "";
  const raw = status.trim();
  if (!raw) return "";
  const key = raw.toLowerCase().replace(/[\s-]+/g, "_");
  const canonical = {
    active: uiText("В работе"),
    in_progress: uiText("В работе"),
    open: uiText("В работе"),
    planned: uiText("В планах"),
    idea: uiText("Идея"),
    draft: uiText("Черновик"),
    on_hold: uiText("На паузе"),
    hold: uiText("На паузе"),
    paused: uiText("На паузе"),
    frozen: uiText("Заморожен"),
    blocked: uiText("Заблокирован"),
    done: uiText("Завершён"),
    completed: uiText("Завершён"),
    finished: uiText("Завершён"),
    closed: uiText("Закрыт"),
    archived: uiText("В архиве"),
    cancelled: uiText("Отменён"),
    canceled: uiText("Отменён"),
  };
  return Object.hasOwn(canonical, key) ? canonical[key] : raw;
}

export function canonicalProjectStatuses() {
  return [
    {value: "active", label: uiText("В работе")},
    {value: "planned", label: uiText("В планах")},
    {value: "on_hold", label: uiText("На паузе")},
    {value: "done", label: uiText("Завершён")},
    {value: "cancelled", label: uiText("Отменён")},
  ];
}

export function statusFilterOptions() {
  return [
    {value: "", label: uiText("Все статусы")},
    {value: "active", label: uiText("Активные")},
    {value: "planned", label: uiText("В планах")},
    {value: "on_hold", label: uiText("На паузе")},
    {value: "closed", label: uiText("Завершённые и архив")},
    {value: "cancelled", label: uiText("Отменённые")},
  ];
}
