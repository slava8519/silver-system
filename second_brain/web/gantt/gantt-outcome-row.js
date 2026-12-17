import {uiText} from "../shared/i18n.js";
import {formatUtcDate} from "../shared/date-format.js";
import {dayOf, isoDay, timelineDates} from "./gantt-axis.js";
import {outcomeOwner, appendOutcome, dueMoved} from "./gantt-outcomes.js";
import {openOutcome} from "./gantt-outcome-form.js";
export {outcomeOwner};

export function acceptsMetric(plan, key) {
  return outcomeOwner(plan, key)?.outcome?.mode !== "deadline";
}

function addDates(ctx, lane, outcome) {
  const {ui, period} = ctx;
  const track = ui.node("div", "gantt-metric-track outcome-track");
  for (const [field, caption] of [
    ["previousDue", uiText("Было")], ["due", uiText("Срок")], ["completed", uiText("Выполнено")],
  ]) {
    if (field === "previousDue" && !dueMoved(outcome)) continue;
    const value = outcome[field];
    const day = dayOf(value);
    if (day === null || day < period.start || day >= period.start + period.size) continue;
    const at = (day - period.start + .5) / period.size;
    const mark = ui.node("span", "outcome-tick");
    if (field === "previousDue") mark.classList.add("outcome-previousDue");
    if (field === "completed") mark.classList.add("outcome-completed");
    mark.style.left = at * 100 + "%";
    mark.title = caption + " · " + formatUtcDate(value, "short");
    if (field === "due") {
      const date = ui.node("b", "", formatUtcDate(value, "numeric"));
      if (at < .22) date.className = "at-start";
      if (at > .78) date.className = "at-end";
      mark.append(date);
    }
    track.append(mark);
  }
  if (track.children.length) lane.append(track);
}

// A date belongs to the result, independently of the span of its work.
export function renderOutcomeRow(ctx, key, body, title, buildLane, progress) {
  const {ui, plan, presenting, closed} = ctx;
  const owner = outcomeOwner(plan, key);
  const outcome = owner?.outcome;
  if (!outcome) return false;
  const deadline = outcome.mode === "deadline";
  const canEdit = !closed && !presenting;
  const dated = outcome.due || outcome.dueQuarter || outcome.completed || outcome.confirmedOnTime;
  const waiting = deadline && !owner.exclusion && plan.tree?.find(row => row.key === key)?.awaitingAcceptance;
  if (!dated && !waiting && (key.startsWith("objective/") || owner.exclusion)) return deadline;
  const trigger = canEdit ? ui.button("", "gantt-metric gantt-outcome", event => {
    if (!ctx.isBusy?.()) openOutcome(ui, plan, key, event.currentTarget, ctx.onRefreshAfterEdit);
  }) : ui.node("div", "gantt-metric gantt-outcome");
  const extra = (deadline || dated) && !owner.exclusion ? progress : null;
  const visible = appendOutcome(ui, trigger, waiting ? {...outcome, awaitingAcceptance:true} : outcome,
    ctx.statusDay == null ? null : isoDay(ctx.statusDay), extra);
  if (!visible && (!canEdit || !deadline)) return deadline;
  if (!visible) trigger.append(ui.node("span", "gantt-metric-label", uiText("Сдача к сроку")));
  if (canEdit) {
    if (!dated && !waiting) trigger.append(ui.node("span", "outcome-set", uiText("Указать срок")));
    trigger.setAttribute("aria-haspopup", "dialog");
    trigger.title = uiText("Тип результата и срок") + " · " + title;
  }
  const row = body.insertRow();
  row.className = "gantt-measure-row gantt-outcome-row " + (key.startsWith("objective/") ? "gantt-objective" : "gantt-result");
  row.dataset.owner = key;
  const lead = row.insertCell();
  lead.className = "gantt-measure-lead";
  lead.colSpan = 2;
  lead.append(trigger);
  const cell = row.insertCell();
  cell.className = "gantt-cell-track";
  if (ctx.mode === "chart") {
    const lane = buildLane();
    addDates(ctx, lane, outcome);
    cell.append(lane);
  } else cell.colSpan = Object.keys(timelineDates).length;
  return deadline;
}
