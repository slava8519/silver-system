import {english, uiLocale, uiText} from "../shared/i18n.js";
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

export function deliveryLabel(value, asOf = null) {
  if (!value) return uiText("Срок не определён");
  if (value.includes("-Q")) return quarterLabel(value);
  if (value.length === 7) return new Intl.DateTimeFormat(uiLocale, {
    month:"long", year:"numeric", timeZone:"UTC",
  }).format(new Date(value + "-01T00:00:00Z"));
  return dateLabel(value, asOf);
}

export function compositionText(row) {
  const {originalCount, activeCount} = row?.composition || {};
  if (originalCount == null || activeCount == null || originalCount === activeCount) return "";
  return uiText("Исходный план — ") + originalCount + " " + uiText("КР") + uiText(", актуальный — ") + activeCount + " " + uiText("КР");
}

export function decisionText(row) {
  return [row.customerDecision ? uiText("По решению заказчика") : uiText("Перенос"), row.title,
    deliveryLabel(row.from) + " → " + deliveryLabel(row.to)].filter(Boolean).join(" · ");
}

export function monthCaption(row) {
  const parts = [];
  if (row?.dueMonth) parts.push(uiText("Срок") + " · " + deliveryLabel(row.dueMonth));
  if (row?.proposedMonth) parts.push(uiText("На подтверждении") + " · " + deliveryLabel(row.proposedMonth));
  const isMetric = row?.mode === "monthly_metric" || row?.mode === "quarterly_metric" || row?.mode === "metric";
  if (!parts.length && !isMetric && !row?.due && !row?.completed && !row?.confirmedOnTime) {
    parts.push(uiText("Требуется определить срок"));
  }
  return parts.join(" · ");
}

function dateLabel(date, asOf) {
  if (!date) return "";
  if (date.slice(0, 4) === asOf?.slice(0, 4)) return formatUtcDate(date, "numeric");
  return english ? formatUtcDate(date, "short") : date.split("-").reverse().join(".");
}

export function agreedDates(row, asOf) {
  const previous = dueMoved(row) && deliveryLabel(row.previousDue || row.previousMonth || row.previousQuarter, asOf);
  const date = row.due || row.dueMonth || row.dueQuarter;
  const current = date ? deliveryLabel(date, asOf) : "";
  return previous && current && previous !== current ? previous + " → " + current : current;
}

export function dueMoved(row) {
  const previous = row.previousDue || row.previousMonth || row.previousQuarter;
  const current = row.due || row.dueMonth || row.dueQuarter;
  if (!current || !previous || row.dueCorrection || previous === current) return false;
  if (row.previousMonth && row.due?.startsWith(row.previousMonth)) return false;
  return !(row.previousQuarter && !row.dueQuarter && quarterOf(current + (row.dueMonth ? "-01" : "")) === row.previousQuarter);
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
  const late = done && (row.due ? done > row.due : row.dueMonth ? done.slice(0,7) > row.dueMonth : row.dueQuarter && quarterOf(done) > row.dueQuarter);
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
  const active = Boolean(row.inProgress || (row.statusGroup === "active" && typeof row.status === "string" && row.status.trim()));
  const {label, status} = outcomeParts({...row, inProgress:active}, asOf, end ? null : row.readiness?.value);
  return [label, end ? "" : status, !end && row.forecast && row.forecast !== row.due
    ? uiText("Прогноз") + " " + dateLabel(row.forecast, asOf) : ""].filter(Boolean).join(" · ");
}
