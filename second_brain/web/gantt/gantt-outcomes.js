import {english, uiText} from "../shared/i18n.js";
import {formatUtcDate} from "../shared/date-format.js";
import {dayOf, isoDay, progressValue, terminalState, todayDay} from "./gantt-axis.js";

export function outcomeOwner(plan, key) {
  const [kind, id] = key.split("/");
  for (const goal of plan.objectives || []) {
    if (kind === "objective" && goal.id === id) return goal;
    if (kind === "result") {
      const match = goal.results.find(row => row.id === id);
      if (match) return match;
    }
  }
  return null;
}

export function quarterLabel(value) {
  if (!value) return "";
  const [year, part] = value.split("-");
  return english ? part + " " + year : ["", "I", "II", "III", "IV"][Number(part[1])] + uiText(" квартал") + " " + year;
}

function dateLabel(date, asOf) {
  if (!date) return "";
  if (date.slice(0, 4) === asOf?.slice(0, 4)) return formatUtcDate(date, "numeric");
  return english ? formatUtcDate(date, "short") : date.split("-").reverse().join(".");
}

export function agreedDates(row, asOf) {
  const previous = dueMoved(row) && (quarterLabel(row.previousQuarter) || dateLabel(row.previousDue, asOf));
  const current = quarterLabel(row.dueQuarter) || dateLabel(row.due, asOf);
  return previous && current && previous !== current ? previous + " → " + current : current;
}

export function dueMoved(row) {
  if (row.previousQuarter && row.due && quarterOf(row.due) === row.previousQuarter) return false;
  return !row.dueCorrection && !!(row.due || row.dueQuarter) && !!(row.previousDue || row.previousQuarter) &&
    (row.previousDue || row.previousQuarter) !== (row.due || row.dueQuarter);
}

function quarterOf(date) {
  return date.slice(0, 4) + "-Q" + Math.ceil(Number(date.slice(5, 7)) / 3);
}

export function outcomeParts(row, asOf, progress = null) {
  const dates = agreedDates(row, asOf);
  const moved = dueMoved(row);
  const start = row.mode && row.start ? uiText("Плановое начало") + " " + dateLabel(row.start, asOf) : "";
  const deadline = dates ? (moved ? uiText("Перенос") : uiText("Срок")) + " " + dates : "";
  const label = [start, deadline].filter(Boolean).join(" · ");
  const done = row.completed;
  const late = done && (row.due ? done > row.due : row.dueQuarter && quarterOf(done) > row.dueQuarter);
  const closed = Boolean(done || row.confirmedOnTime);
  const score = progressValue(progress);
  let status = "";
  if (late) status = uiText("Выполнено позже срока");
  else if (closed) status = "✓ " + (dates || row.confirmedOnTime ? uiText("Выполнено в срок") : uiText("Выполнено"));
  else if (row.awaitingAcceptance) status = uiText("Ожидает приёмки");
  else if (row.inProgress || (score !== null && score > 0 && score < 100)) status = uiText("В работе");
  if (done) status += " " + dateLabel(done, asOf);
  return {label, status, moved, closed, late:Boolean(late)};
}

export function appendOutcome(ui, parent, row, asOf, progress = null) {
  const {label, status, moved, closed, late} = outcomeParts(row, asOf, progress);
  if (!label && !status) return false;
  const line = ui.node("span", "outcome-line");
  if (label) line.append(ui.node("span", moved ? "outcome-move" : "outcome-date", label));
  if (status) line.append(ui.node("strong", closed && !late ? "outcome-done" : "", status));
  parent.append(line);
  return true;
}

export function taskDueText(row, day = todayDay()) {
  if (!row.due || dayOf(row.due) === null) return "";
  const end = terminalState(row);
  if (end?.kind === "cancelled" || (end && !dueMoved(row))) return "";
  const asOf = day == null ? null : isoDay(day);
  const statusText = row.status?.trim?.().replace(/^[^\p{L}\p{N}]+/u, "") || "";
  const active = /^(в работе|в процессе|начата|начато|выполняется|in[ _-]progress|ongoing|started)$/iu.test(statusText);
  const {label, status} = outcomeParts({...row, inProgress:active}, asOf, end ? null : row.readiness?.value);
  return [label, end ? "" : status, !end && row.forecast && row.forecast !== row.due
    ? uiText("Прогноз") + " " + dateLabel(row.forecast, asOf) : ""].filter(Boolean).join(" · ");
}
