import {uiText} from "../shared/i18n.js";
import {createNumberFormatter, formatUtcDate} from "../shared/date-format.js";
// Date-only fields are calendar days. A DST transition must occupy the same width as any other day.
const dayMs = 86400000;
const percentNumber = createNumberFormatter({maximumFractionDigits:2});

export const dateLabels = Object.freeze({
  start: uiText("Начало"), due: uiText("Согласованный срок"), forecast: uiText("Прогноз"), completed: uiText("Факт завершения")
});

export const timelineDates = Object.freeze({
  start: dateLabels.start, baseline: uiText("Базовая дата плана"), due: dateLabels.due,
  forecast: dateLabels.forecast, completed: dateLabels.completed
});

// Readiness is a recorded measurement. A completion date and a missing
// measurement are independent of it, including on a frozen plan.
export function progressValue(value) {
  if (typeof value !== "number" && (typeof value !== "string" || !value.trim())) return null;
  const number = Number(value);
  return Number.isFinite(number) && number >= 0 && number <= 100 ? number : null;
}

export function progressText(value) {
  const number = progressValue(value);
  if (number === null) return "—";
  const text = percentNumber.format(number);
  if (text === "0" && number > 0) return "<" + percentNumber.format(0.01) + "%";
  if (text === "100" && number < 100) return ">" + percentNumber.format(99.99) + "%";
  return text + "%";
}

/** @param {string[]} values @param {string} group @returns {[string, string][]} */
function statusEntries(values, group) {
  return values.map(value => [value, group]);
}

const terminalStatuses = new Map([
  ...statusEntries(["done", "completed", "complete", "finished", "готово", "завершено", "завершен", "завершена", "выполнено", "выполнен", "выполнена"], "finished"),
  ...statusEntries(["closed", "закрыто", "закрыт", "закрыта"], "closed"),
  ...statusEntries(["canceled", "cancelled", "отмена", "отменено", "отменен", "отменена"], "cancelled")
]);

export function terminalState(row) {
  const resolution = row.resolution?.status ?? row.resolutionStatus;
  if (resolution === "cancelled") return {kind:"cancelled", text:uiText("Отменено (вне расчёта ОКР)")};
  if (dayOf(row.completed) !== null) return {kind:"completion", text:uiText("Завершено")};
  if (resolution === "accepted_by_stakeholder") return {kind:"finished", text:uiText("Принято заказчиком (100% в ОКР)")};
  const raw = typeof row.status === "string" ? row.status.trim() : "";
  const status = raw.toLowerCase().replaceAll("ё", "е").replace(/^[^\p{L}\p{N}]+/u, "").trim();
  const terminal = terminalStatuses.get(status);
  return terminal ? {kind:terminal, text:uiText("Статус в карточке · ") + raw} : null;
}

export function upcomingDeadline(row, asOf) {
  const due = dayOf(row.due);
  return due !== null && due >= asOf && !row.closed && !terminalState(row);
}

// The chart describes stored dates relative to the selected snapshot. A
// readiness estimate (even 100%) does not establish completion.
export function scheduleState(row, asOf) {
  const terminal = terminalState(row);
  if (terminal) return terminal;
  const forecast = dayOf(row.forecast), due = dayOf(row.due), baseline = dayOf(row.baseline);
  if (Number.isFinite(asOf)) {
    const dates = [];
    if (due !== null && due < asOf) dates.push(uiText("срок"));
    if (forecast !== null && forecast < asOf) dates.push(uiText("прогноз"));
    if (dates.length) return {kind:"overdue", text:(dates.length === 2 ? uiText("Прошли ") : uiText("Прошёл ")) + dates.join(uiText(" и ")) + uiText(" · дата завершения не записана")};
  }
  if (forecast !== null && (due ?? baseline) !== null && forecast > (due ?? baseline)) {
    return {kind:"delay", text:uiText("Прогноз позже ") + (due !== null ? uiText("согласованного срока") : uiText("базовой даты"))};
  }
  return {kind:"", text:""};
}

export function intervalEnd(row) {
  return [row.due, row.completed, row.forecast, row.baseline].find(value => dayOf(value) !== null);
}

// Fill the correct portion after clipping, even when the visible window starts
// halfway through a long task or one-day milestone-adjacent interval.
export function visibleFill(start, end, window, value) {
  const number = progressValue(value);
  const first = dayOf(start), last = dayOf(end);
  if (number === null || first === null || last === null || first > last) return null;
  const left = Math.max(first, window.start), right = Math.min(last + 1, window.start + window.size);
  if (left >= right) return null;
  const edge = first + (last + 1 - first) * number / 100;
  return Math.min(100, Math.max(0, (edge - left) / (right - left) * 100));
}

export function dayOf(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return null;
  const time = Date.parse(value + "T00:00:00Z");
  if (!Number.isFinite(time) || new Date(time).toISOString().slice(0, 10) !== value) return null;
  return time / dayMs;
}

export function todayDay() {
  const date = new Date();
  return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / dayMs;
}

export function dateText(value) {
  const day = dayOf(value);
  if (day === null) return value ? uiText("Проверить дату") : uiText("Без даты");
  return formatUtcDate(day * dayMs, "short");
}

export function dateRangeText(start, end) {
  return start === end ? dateText(start) : dateText(start) + " — " + dateText(end);
}

export function shortDay(day) { return formatUtcDate(day * dayMs, "dayMonth"); }
export function isoDay(day) { return new Date(day * dayMs).toISOString().slice(0, 10); }

export function calendarYear(day, offset = 0) {
  const year = new Date(day * dayMs).getUTCFullYear() + offset;
  const start = Date.UTC(year, 0, 1) / dayMs;
  return {start, size: Date.UTC(year + 1, 0, 1) / dayMs - start, zoom: "year"};
}

export function calendarQuarter(day, offset = 0) {
  const date = new Date(day * dayMs);
  const year = date.getUTCFullYear();
  const month = (Math.floor(date.getUTCMonth() / 3) + offset) * 3;
  const start = Date.UTC(year, month, 1) / dayMs;
  const end = Date.UTC(year, month + 3, 1) / dayMs;
  return {start, size: end - start, zoom: "quarter"};
}

export function zoomPeriod(action, period, fitFn, today) {
  if (action === "fit") return fitFn();
  if (action === "quarter" || (action === "today" && period?.zoom === "quarter")) {
    // Use the live or snapshot date even when the work spans several quarters.
    return calendarQuarter(today ?? period.start + Math.floor(period.size / 2));
  }
  if (action === "year") {
    const base = period ? period.start + Math.floor(period.size / 2) : today;
    return calendarYear(base);
  }
  if (action === "prev" || action === "next") {
    const direction = action === "prev" ? -1 : 1;
    if (period?.zoom === "quarter") return calendarQuarter(period.start, direction);
    if (period?.zoom === "year") return calendarYear(period.start, direction);
    const size = period?.zoom ? period.size : 14;
    return {start: period.start + direction * size, size, zoom: String(size)};
  }
  if (action === "today") {
    if (period?.zoom === "year") return calendarYear(today);
    const size = period?.zoom ? period.size : 14;
    return {start: today - Math.floor(size / 2), size, zoom: String(size)};
  }
  const size = Number(action);
  const center = period ? period.start + Math.floor(period.size / 2) : today;
  return {start: center - Math.floor(size / 2), size, zoom: String(size)};
}

export function fitWindow(rows, today, project) {
  let first = Infinity, last = -Infinity;
  if (project) {
    for (const boundary of [project.projectStart, project.due]) {
      const day = dayOf(boundary);
      if (day !== null) { first = Math.min(first, day); last = Math.max(last, day); }
    }
  }
  for (const row of rows) {
    for (const field of Object.keys(timelineDates)) {
      if (row.kind === "milestone" && field === "start") continue;
      const day = dayOf(row[field]);
      if (day !== null) { first = Math.min(first, day); last = Math.max(last, day); }
    }
  }
  if (!Number.isFinite(first)) first = last = today;
  const padding = Math.max(2, Math.ceil((last - first) * .035));
  const start = first - padding;
  return {start, size: Math.max(14, last - start + padding + 1)};
}

// On the six-week and quarterly scales, keep weeks aligned to Mondays and
// label each month over the slice of the calendar actually visible.
function weeklyScale(size) { return size > 35 && size <= 183; }

export function monthBands({start, size, zoom}) {
  if (zoom === "year" || !weeklyScale(size)) return [];
  const end = start + size;
  const bands = [];
  for (let first = start; first < end;) {
    const date = new Date(first * dayMs);
    const year = date.getUTCFullYear();
    const label = formatUtcDate(date, "monthName");
    date.setUTCDate(1);
    date.setUTCMonth(date.getUTCMonth() + 1);
    const next = Math.min(end, date.getTime() / dayMs);
    bands.push({day: first, at: (first - start) / size, width: (next - first) / size, label, year});
    first = next;
  }
  return bands;
}

export function ticks({start, size, zoom}) {
  if (zoom === "year") {
    const year = new Date(start * dayMs).getUTCFullYear();
    return Array.from({length: 12}, (_, month) => {
      const day = Date.UTC(year, month, 1) / dayMs;
      return {day, at: (day - start) / size, label: formatUtcDate(day * dayMs, "monthName")};
    });
  }
  if (weeklyScale(size)) {
    const step = size <= 112 ? 7 : 14;
    const monday = start + (8 - new Date(start * dayMs).getUTCDay()) % 7;
    const marks = [];
    for (let day = monday; day < start + size; day += step) {
      marks.push({day, at: (day - start) / size, label: formatUtcDate(day * dayMs, "numeric")});
    }
    return marks;
  }
  const step = [1, 2, 3, 7, 14, 28, 60, 90, 180, 365].find(number => size / number <= 10) || Math.ceil(size / 8);
  const ticks = [];
  for (let day = start; day < start + size; day += step) {
    const at = (day - start) / size;
    const label = size <= 35 ? String(new Date(day * dayMs).getUTCDate()) :
      formatUtcDate(day * dayMs, size > 700 ? "short" : "dayMonth");
    ticks.push({day, at, label});
  }
  return ticks;
}

export function windowTitle({start, size}) {
  const first = new Date(start * dayMs), last = new Date((start + size - 1) * dayMs);
  if (first.getUTCFullYear() === last.getUTCFullYear()) {
    if (first.getUTCMonth() === last.getUTCMonth()) return formatUtcDate(first, "monthYear");
    return formatUtcDate(first, "dayMonth") + " — " + formatUtcDate(last, "short");
  }
  return formatUtcDate(first, "short") + " — " + formatUtcDate(last, "short");
}

// Choose a side of the actual tick, keeping its caption in the same month.
// The grid still shows the tick at its recorded position if neither side fits.
export function tickAlignments(ticks, months, width, labelWidths, occupied) {
  let previousEnd = -Infinity;
  const clear = (start, end) => !occupied || end + 2 <= occupied[0] || start >= occupied[1] + 2;
  return ticks.map((tick, index) => {
    const month = months.find((band, i) => tick.day >= band.day && (!months[i + 1] || tick.day < months[i + 1].day));
    const left = Math.max(previousEnd + 2, month ? month.at * width : 0);
    const right = month ? (month.at + month.width) * width : width;
    const x = tick.at * width, size = labelWidths[index];
    if (x >= left - .01 && x + size <= right + .01 && clear(x, x + size)) {
      previousEnd = x + size;
      return "after";
    }
    if (x - size >= left - .01 && x <= right + .01 && clear(x - size, x)) {
      previousEnd = x;
      return "before";
    }
    return "hidden";
  });
}

export function plot(row, window) {
  const start = row.kind === "milestone" ? null : dayOf(row.start), due = dayOf(row.due);
  if (start === null && due === null) return {kind: "undated"};
  if (start !== null && due !== null && start > due) return {kind: "invalid"};
  const first = start ?? due, last = due ?? start;
  const end = window.start + window.size;
  if (last < window.start) return {kind: "earlier"};
  if (first >= end) return {kind: "later"};
  if (start === null || due === null) {
    return {kind: start === null ? "due" : "start", at: (first - window.start + .5) / window.size};
  }
  return {kind: "range", at: Math.max(0, (first - window.start) / window.size),
    end: Math.min(1, (last + 1 - window.start) / window.size), before: first < window.start, after: last >= end};
}

export function scheduleMarks(row, window) {
  const end = intervalEnd(row);
  // A baseline from a previous schedule may precede today's start after replanning.
  // Keep its date marker without drawing an inverted duration.
  const start = dayOf(row.start);
  const oldBaseline = start !== null && end !== undefined && end === row.baseline && !row.completed && !row.forecast && !row.due && dayOf(end) < start;
  const base = plot({...row, due: oldBaseline ? null : end}, window);
  const marks = [];
  if (["range", "start", "invalid"].includes(base.kind)) marks.push(base);
  const outside = new Set();
  if (base.kind !== "invalid" && Object.keys(timelineDates).some(field => row[field] && dayOf(row[field]) === null)) {
    marks.push({kind: "invalid"});
  }
  for (const field of ["baseline", "due", "forecast", "completed"]) {
    if (dayOf(row[field]) === null) continue;
    const point = plot({due: row[field]}, window);
    if (point.kind === "due") marks.push({kind: field, at: point.at});
    else outside.add(point.kind);
  }
  if (marks.length) return marks;
  if (base.kind === "earlier" || base.kind === "later") outside.add(base.kind);
  return [{kind: outside.size > 1 ? "outside" : [...outside][0] || "undated"}];
}
