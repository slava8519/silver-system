import {uiText} from "../shared/i18n.js";
import {dayOf, namedQuarter, todayDay} from "./gantt-axis.js";

const DAY_MS = 86400000;
const PERIOD_RE = /^(?!0000)(\d{4})-Q([1-4])$/;

function toDay(value) {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string") return dayOf(value.slice(0, 10));
  return null;
}

export function planQuarter(plan) {
  if (!plan || typeof plan !== "object") return null;
  const startDay = dayOf(plan.start);
  const endDay = dayOf(plan.end);
  const periodMatch = typeof plan.period === "string" ? PERIOD_RE.exec(plan.period.trim()) : null;
  if (periodMatch) {
    const year = Number(periodMatch[1]);
    const quarter = Number(periodMatch[2]);
    const qStart = Date.UTC(year, (quarter - 1) * 3, 1) / DAY_MS;
    const qEnd = Date.UTC(year, quarter * 3, 1) / DAY_MS;
    if (startDay !== null && endDay !== null && startDay <= endDay) {
      return {start: startDay, size: endDay - startDay + 1, zoom: "quarter"};
    }
    return {start: qStart, size: qEnd - qStart, zoom: "quarter"};
  }
  if (startDay !== null && endDay !== null && startDay <= endDay) {
    return {start: startDay, size: endDay - startDay + 1, zoom: "quarter"};
  }
  return namedQuarter(plan.title);
}

export function quarterMonths(plan) {
  const periodMatch = typeof plan?.period === "string" ? PERIOD_RE.exec(plan.period.trim()) : null;
  if (periodMatch) {
    const year = periodMatch[1];
    const startMonth = (Number(periodMatch[2]) - 1) * 3 + 1;
    return [0, 1, 2].map(offset => year + "-" + String(startMonth + offset).padStart(2, "0"));
  }
  const quarter = planQuarter(plan);
  if (!quarter) return [];
  const d = new Date(quarter.start * DAY_MS);
  const year = d.getUTCFullYear();
  const month0 = d.getUTCMonth();
  return [0, 1, 2].map(offset => {
    const cur = new Date(Date.UTC(year, month0 + offset, 1));
    return cur.getUTCFullYear() + "-" + String(cur.getUTCMonth() + 1).padStart(2, "0");
  });
}

export function readDraftParam(hashSearch) {
  if (!hashSearch) return null;
  if (hashSearch instanceof URLSearchParams) {
    const val = hashSearch.get("draft");
    return val === "0" || val === "1" ? val : null;
  }
  const raw = String(hashSearch);
  const query = raw.includes("?") ? raw.split("?")[1] : raw.replace(/^\?/, "");
  const val = new URLSearchParams(query).get("draft");
  return val === "0" || val === "1" ? val : null;
}

export function isDraftShowMode(data, hashSearch = "", today = todayDay()) {
  const param = readDraftParam(hashSearch);
  if (param === "0") return false;
  if (param === "1") return true;
  if (!data || typeof data !== "object") return false;
  const plan = data.plan && typeof data.plan === "object" ? data.plan : data;
  const status = plan.status;
  if (data.readOnly || data.snapshotId || data.historical || status === "closed") return false;
  if (status === "draft") return true;
  if (status !== "active") return false;
  const quarter = planQuarter(plan);
  if (!quarter) return false;
  const todayVal = toDay(today) ?? todayDay();
  const asOfVal = toDay(data.asOf ?? data.readinessAsOf);
  return todayVal < quarter.start || (asOfVal !== null && asOfVal < quarter.start);
}

export function withDraftParam(urlOrHash, draftParam) {
  const raw = String(urlOrHash || "");
  const mode = draftParam === true ? "1" : draftParam === false ? "0" : draftParam;
  const applyToHash = hash => {
    const qIdx = hash.indexOf("?");
    const base = qIdx >= 0 ? hash.slice(0, qIdx) : hash;
    const params = new URLSearchParams(qIdx >= 0 ? hash.slice(qIdx + 1) : "");
    if (mode === "1" || mode === "0") params.set("draft", mode);
    else params.delete("draft");
    return base + (params.size ? "?" + params : "");
  };
  if (/^[a-z]+:\/\//i.test(raw)) {
    const url = new URL(raw);
    url.hash = applyToHash(url.hash);
    return url.href;
  }
  return applyToHash(raw);
}

export function draftToggleControl(ctx) {
  const {ui, data, draftShowMode, onToggle} = ctx || {};
  if (!ui || !data) return null;
  const plan = data.plan && typeof data.plan === "object" ? data.plan : data;
  if (data.readOnly || data.snapshotId || data.historical || plan.status === "closed") return null;
  const active = Boolean(draftShowMode);
  const cls = active
    ? "gantt-tool gantt-draft-toggle is-active"
    : "gantt-tool gantt-tool-ghost gantt-draft-toggle";
  const btn = ui.button(uiText("Режим драфта"), cls, event => onToggle?.(!active, event));
  btn.dataset.control = "draft-mode";
  btn.setAttribute("aria-pressed", String(active));
  btn.title = active
    ? uiText("Выйти из чистого показа драфта")
    : uiText("Показать план в режиме драфта без текущего %");
  return btn;
}

export function draftModeBadge(ui) {
  const badge = ui.node("span", "kr-draft-badge", uiText("Драфт плана · без текущих %"));
  badge.setAttribute("role", "status");
  return badge;
}
