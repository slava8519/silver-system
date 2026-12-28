import {uiText} from "../shared/i18n.js";
import {formatUtcDate} from "../shared/date-format.js";
import {dateText, dayOf, isoDay, timelineDates, deliveryWindow} from "./gantt-axis.js";
import {agreedDates, outcomeOwner, outcomeParts, appendOutcome, dueMoved, monthCaption, compositionText, decisionText} from "./gantt-outcomes.js";
import {openOutcome} from "./gantt-outcome-form.js";
import {krDueSummary} from "./gantt-okr-values.js";
export {outcomeOwner};

export function deliveryLine(ctx, key, title, lead) {
  const owner = outcomeOwner(ctx.plan, key);
  if (key.startsWith("objective/")) {
    const note = compositionText(owner);
    if (note) lead.append(ctx.ui.node("span", "delivery-composition", note));
    for (const decision of ctx.plan.decisions || []) {
      if (decision.objectiveId !== owner?.id) continue;
      const line = ctx.ui.node("span", "delivery-composition", decisionText(decision));
      if (decision.reason) line.title = decision.reason;
      lead.append(line);
    }
    return;
  }
  if (!owner || !key.startsWith("result/") || owner.exclusion) return;
  if (owner.planned && !ctx.draftShowMode) lead.append(ctx.ui.node("span", "delivery-neutral", uiText("Запланировано")));
  const caption = monthCaption(owner.outcome);
  if (!caption) return;
  const control = outcomeControl(ctx, key, title, "delivery-month");
  control.textContent = caption;
  if (owner.outcome?.proposedMonth) {
    control.classList.add("is-proposed");
    if (owner.outcome.proposalReason) control.title = owner.outcome.proposalReason;
  }
  lead.append(control);
}

export function acceptsMetric(plan, key) {
  if (key.startsWith("objective/")) return Boolean(outcomeOwner(plan, key));
  return outcomeOwner(plan, key)?.outcome?.mode !== "deadline";
}

function addDates(ctx, lane, outcome, inline = false) {
  const {ui, period} = ctx;
  const track = ui.node("div", "gantt-metric-track outcome-track");
  for (const [field, caption] of [
    ["start", uiText("Плановое начало")], ["previousDue", uiText("Было")],
    ["due", uiText("Срок")], ["completed", uiText("Выполнено")],
  ]) {
    if (inline && outcome.start && outcome.due && (field === "start" || field === "due")) continue;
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
    if (field === "due" && !inline) {
      const date = ui.node("b", "", formatUtcDate(value, "numeric"));
      if (at < .22) date.className = "at-start";
      if (at > .78) date.className = "at-end";
      mark.append(date);
    }
    track.append(mark);
  }
  if (track.children.length) lane.append(track);
}

function outcomeControl(ctx, key, title, classes) {
  const {ui, plan} = ctx;
  if (ctx.closed || ctx.presenting) return ui.node("span", classes);
  const trigger = ui.button("", classes, event => {
    if (!ctx.isBusy?.()) openOutcome(ui, plan, key, event.currentTarget, ctx.onRefreshAfterEdit);
  });
  trigger.setAttribute("aria-haspopup", "dialog");
  trigger.title = uiText("Тип результата и срок") + " · " + title;
  return trigger;
}

// Use the result's existing cells in both layouts, even if it has no initiatives.
export function renderResultOutcome(ctx, key, title, container, progress, metricLead = null) {
  const {plan, ui, period} = ctx;
  const owner = outcomeOwner(plan, key);
  const row = owner.outcome;
  // The measurement track owns the lane. Keep rescheduled dates beside the
  // result instead. Month captions already have a separate control there.
  if (metricLead) {
    if (!owner.exclusion && dueMoved(row) && !monthCaption(row)) {
      const move = outcomeControl(ctx, key, title, "delivery-month gantt-outcome");
      move.textContent = uiText("Перенос") + " · " + agreedDates(row, null);
      metricLead.append(move);
    }
    return;
  }
  const waiting = row.mode === "deadline" && !owner.exclusion &&
    plan.tree?.find(item => item.key === key)?.awaitingAcceptance;
  const parts = outcomeParts({...row, awaitingAcceptance:waiting}, null, owner.exclusion ? null : progress);
  const control = outcomeControl(ctx, key, title, "gantt-outcome gantt-result-date");
  const canSet = !row.due && !row.dueMonth && !row.proposedMonth && !row.dueQuarter && !parts.closed && !waiting && !owner.exclusion &&
    row.mode === "deadline" && !ctx.closed && !ctx.presenting;
  if (canSet) control.classList.add("outcome-set");
  const description = [parts.label, parts.status].filter(Boolean).join(" · ");
  control.title = [control.title, description].filter(Boolean).join(" · ");
  control.setAttribute("aria-label", control.title);
  const dates = canSet ? uiText("Указать срок") : agreedDates(row, null);
  if (ctx.mode === "list") {
    const metricDue = krDueSummary(owner, plan.period);
    if (metricDue) {
      for (const field of Object.keys(timelineDates)) {
        const cell = container.insertCell();
        cell.textContent = field === "due" ? metricDue : "—";
      }
      return;
    }
    for (const field of Object.keys(timelineDates)) {
      const cell = container.insertCell();
      if (field === "due" && (dates || parts.closed || waiting)) {
        control.textContent = dates || parts.status;
        cell.append(control);
      } else cell.textContent = row[field] ? dateText(row[field]) : "—";
    }
    return;
  }
  if (!canSet && !parts.label && !parts.closed && !waiting && !row.proposedMonth) return;
  const month = deliveryWindow(row);
  if (month) {
    const start = Math.max(period.start, month.start);
    const end = Math.min(period.start + period.size, month.end);
    if (end > start) {
      const strip = ui.node("span", "delivery-window" + (month.proposed ? " is-proposed" : ""));
      strip.style.left = 100 * (start - period.start) / period.size + "%";
      strip.style.width = 100 * (end - start) / period.size + "%";
      strip.title = monthCaption(row);
      container.append(strip);
    }
    addDates(ctx, container, row, true);
    return;
  }
  const day = dayOf(row.due);
  const at = day === null ? null : (day - period.start + (row.start ? 1 : .5)) / period.size;
  const compact = at !== null && !parts.moved;
  const text = compact ? formatUtcDate(row.due, "numeric") : dates || parts.status;
  addDates(ctx, container, row, true);
  if (!text) return;
  container.classList.add("gantt-result-dated");
  if (compact) {
    control.style.left = "clamp(25px, " + at * 100 + "%, 100% - 25px)";
  }
  const edge = at === null ? "" : at <= 0 ? "← " : at > 1 ? "→ " : "";
  const state = parts.late ? "! " : parts.closed ? "✓ " : "";
  control.textContent = edge + (text === parts.status ? "" : state) + text;
  if (parts.status && text !== parts.status) control.append(ui.node("span", "okr-sr", parts.status));
  container.append(control);
}

// Objectives use a banner spanning the entire table and have no timeline cell.
export function renderOutcomeRow(ctx, key, body, title, buildLane, progress) {
  const {ui, plan} = ctx;
  const owner = outcomeOwner(plan, key);
  const outcome = owner?.outcome;
  if (!outcome) return false;
  const deadline = outcome.mode === "deadline";
  if (key.startsWith("result/")) return deadline;
  const dated = outcome.due || outcome.dueQuarter || outcome.completed || outcome.confirmedOnTime;
  const waiting = deadline && !owner.exclusion && plan.tree?.find(row => row.key === key)?.awaitingAcceptance;
  if (!dated && !waiting) return deadline;
  const trigger = outcomeControl(ctx, key, title, "gantt-metric gantt-outcome");
  const extra = (deadline || dated) && !owner.exclusion ? progress : null;
  const visible = appendOutcome(ui, trigger, waiting ? {...outcome, awaitingAcceptance:true} : outcome,
    ctx.statusDay == null ? null : isoDay(ctx.statusDay), extra);
  if (!visible) return deadline;
  const row = body.insertRow();
  row.className = "gantt-measure-row gantt-outcome-row gantt-objective";
  row.dataset.owner = key;
  const lead = row.insertCell();
  lead.className = "gantt-measure-lead";
  lead.colSpan = ctx.mode === "list" ? 3 : 2;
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
