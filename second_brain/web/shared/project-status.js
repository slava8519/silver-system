import {uiText} from "./i18n.js";

// Python uses a word boundary after a letter. JS \b only recognizes ASCII word characters.
const END = "(?![\\p{L}\\p{N}_])";
const PREFIX = "^[^\\p{L}\\p{N}]*";

const CANCELLED_RE = new RegExp(
  `${PREFIX}(?:cancelled|canceled|отмен[её]н[аоы]?|отмена)${END}`,
  "iu",
);
const DONE_RE = new RegExp(
  `${PREFIX}(?:done|completed|complete|finished|closed|archived|заверш[её]н[аоы]?|закрыт[аоы]?|выполнен[аоы]?|сдан[аоы]?|в\\s+архиве|архив)${END}`,
  "iu",
);
const ON_HOLD_RE = new RegExp(
  `${PREFIX}(?:on[\\s_-]*hold|hold|paused?|frozen|deferred|postponed|blocked|на\\s+паузе|пауза|заморожен[аоы]?|приостановлен[аоы]?|отложен[аоы]?|заблокирован[аоы]?|на\\s+удержании)${END}`,
  "iu",
);
const PLANNED_RE = new RegExp(
  `${PREFIX}(?:planned|idea|draft|backlog|proposed|идея|планируется|в\\s+планах|черновик|бэклог)${END}`,
  "iu",
);

const SORT_RANK = Object.freeze({
  active: 0,
  planned: 1,
  on_hold: 2,
  done: 3,
  cancelled: 4,
});

export function projectStatusGroup(status) {
  if (typeof status !== "string") return "active";
  const text = status.trim();
  if (!text) return "active";
  if (CANCELLED_RE.test(text)) return "cancelled";
  if (DONE_RE.test(text)) return "done";
  if (ON_HOLD_RE.test(text)) return "on_hold";
  if (PLANNED_RE.test(text)) return "planned";
  return "active";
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
