import {uiText} from "../shared/i18n.js";
import {appendGroupLabel, goalProgress} from "./gantt-board.js";
import {appendOutcome, compositionText, decisionText, deliveryLabel, monthCaption} from "./gantt-outcomes.js";
import {appendCaption, appendMetricFacts} from "./metric-caption.js";
import {addFragment} from "./delivery-fragment.js";
import {evidence} from "./gantt-detail-facts.js";

function readiness(ui, title, row, goal = false) {
  const progress = goalProgress(ui.node, row.workReadiness, row.workEstimated,
    goal ? "period-progress period-objective-progress" : "period-progress period-result-progress");
  if (progress) {
    progress.title = uiText("Готовность работ");
    progress.setAttribute("aria-label", progress.title + " · " + progress.textContent);
    title.append(progress);
  } else if (row.planned) title.append(ui.node("span", "delivery-neutral", uiText("Запланировано")));
  else if (goal) title.append(ui.node("span", "delivery-neutral", "—"));
}

function linkToPlan(ui, data, result) {
  const query = new URLSearchParams({okr:result.id, asOf:data.asOf});
  if (data.metricMonth) query.set("metricMonth", data.metricMonth);
  return ui.link(uiText("Гант"), "#plan/" + encodeURIComponent(data.id) + "?" + query, "text-link delivery-chart-link");
}

function reading(ui, card, metric, parentTitle, presenting) {
  const row = ui.node(presenting ? "div" : "details", "period-reading");
  const caption = ui.node(presenting ? "div" : "summary");
  appendCaption(ui, caption, metric, parentTitle);
  row.append(caption);
  if (!presenting) {
    const details = ui.node("div", "metric-proof");
    details.append(ui.node("b", "", metric.title));
    appendMetricFacts(ui, details, metric);
    row.append(details);
  }
  card.append(row);
}

function addCard(ui, parent, result, ctx) {
  const {node, button} = ui;
  const card = node("section", "period-result delivery-card");
  card.dataset.result = result.id;
  const heading = node("h3", "gantt-result");
  appendGroupLabel(node, heading, "result", result.title);
  readiness(ui, heading, result);
  card.append(heading);
  const due = node("div", "delivery-due");
  const outcome = result.outcome || {};
  if (result.outcome && (!outcome.dueMonth || outcome.completed || outcome.confirmedOnTime)) {
    appendOutcome(ui, due, outcome, ctx.asOf);
  }
  const caption = monthCaption(outcome);
  const label = caption || uiText("Изменить срок");
  if (ctx.canEdit) {
    const edit = button(label, "period-edit period-outcome-edit", () => ctx.onOutcome("result/" + result.id, edit));
    edit.setAttribute("aria-label", label + " · " + result.title);
    edit.setAttribute("aria-haspopup", "dialog");
    if (outcome.proposedMonth) edit.classList.add("is-proposed");
    due.append(edit);
  } else if (caption) due.append(node("span", outcome.proposedMonth ? "is-proposed" : "", caption));
  if (!ctx.presenting) {
    if (!ctx.report.snapshotId) due.append(linkToPlan(ui, ctx.report, result));
    const sources = [...(outcome.proposalSources || []), ...(outcome.sources || [])];
    if (sources.length || outcome.proposalReason) {
      const details = node("details", "delivery-sources");
      details.append(node("summary", "", uiText("Основания")));
      if (outcome.proposalReason) details.append(node("p", "", outcome.proposalReason));
      if (sources.length) details.append(evidence(ui, null, {sources}));
      due.append(details);
    }
  }
  if (due.children.length) card.append(due);
  for (const metric of result.metrics || []) {
    if (!ctx.presenting || !metric.excluded) reading(ui, card, metric, result.title, ctx.presenting);
  }
  parent.append(card);
}

function monthGrid(ui, panel, results, ctx) {
  const {node} = ui;
  const grid = node("div", "period-months delivery-grid");
  const buckets = new Map();
  for (const month of ctx.report.months) {
    const box = node("section", "period-month");
    box.dataset.month = month;
    const heading = node("div", "period-month-head");
    heading.append(node("h4", "", ctx.monthName(month)));
    if (month === ctx.asOf.slice(0,7)) box.setAttribute("aria-current", "date");
    box.append(heading);
    grid.append(box);
    buckets.set(month, box);
  }
  panel.append(grid);
  const unknown = node("div", "delivery-undated");
  const other = node("div", "delivery-other");
  for (const result of results) {
    const month = result.deliveryMonth;
    if (!month || buckets.has(month)) {
      addCard(ui, buckets.get(month) || unknown, result, ctx);
    } else {
      const text = [result.title, deliveryLabel(month), result.deliveryStatus === "proposed" ? uiText("На подтверждении") : ""]
        .filter(Boolean).join(" · ");
      const line = node("div", "delivery-reference");
      if (ctx.presenting || ctx.report.snapshotId || ctx.report.readOnly) line.textContent = text;
      else {
        const query = new URLSearchParams({tab:"report", okr:result.id, asOf:month + "-01"});
        line.append(ui.link(text, "#plan/" + encodeURIComponent(ctx.report.id) + "?" + query, "text-link"));
      }
      other.append(line);
    }
  }
  if (unknown.children.length) panel.append(node("h4", "delivery-unset-title", uiText("Требуется определить срок")), unknown);
  if (other.children.length) panel.append(other);
}

function inScope(row, scope) {
  return !scope || scope === row.objectiveId || scope === row.resultId || row.resultIds?.includes(scope);
}

function decisions(ui, panel, rows, ctx) {
  for (const row of rows) {
    const line = ui.node("div", "delivery-decision");
    line.append(ui.node("strong", "", decisionText(row)));
    if (!ctx.presenting && row.sources?.length) line.append(evidence(ui, null, row));
    if (!ctx.presenting && row.taskId && !ctx.report.snapshotId) {
      const params = new URLSearchParams({task:row.taskId, asOf:ctx.report.asOf});
      line.append(ui.link(uiText("Гант"), "#plan/" + encodeURIComponent(ctx.report.id) + "?" + params, "text-link"));
    }
    if (!ctx.presenting && row.targetPlanId && row.targetPlanId !== ctx.report.id && !ctx.report.snapshotId) {
      const params = new URLSearchParams({okr:row.resultId});
      line.append(ui.link(uiText("Перейти к плану"), "#plan/" + encodeURIComponent(row.targetPlanId) + "?" + params, "text-link"));
    }
    panel.append(line);
  }
}

export function deliveryReport(ui, body, report, scope, folds, ctx) {
  const {node} = ui;
  ctx.report = report;
  const included = new Set();
  for (const goal of report.objectives) {
    const results = goal.results.filter(r => !scope || scope === goal.id || scope === r.id);
    const moves = (report.decisions || []).filter(r => r.objectiveId === goal.id && inScope(r, scope));
    if (scope && scope !== goal.id && !results.length && !moves.length) continue;
    const group = node("section", "period-objective delivery-objective");
    const panel = node("div", "period-objective-content");
    const head = node("div", "period-objective-head");
    const title = node("h2");
    const heading = folds ? folds.add(goal.id, title, panel) : title;
    appendGroupLabel(node, heading, "objective", goal.title);
    readiness(ui, heading, goal, true);
    head.append(title);
    group.append(head);
    if (!scope || scope === goal.id) addFragment(ui, panel, goal, "summary", ctx);
    const note = compositionText(goal);
    if (note) panel.append(node("p", "delivery-composition", note));
    if (goal.outcome || ctx.editing) {
      const line = node("div", "period-readings");
      if (goal.outcome) appendOutcome(ui, line, goal.outcome, report.asOf);
      if (ctx.editing) {
        const edit = ui.button(uiText("Тип результата и срок"), "period-edit period-outcome-edit",
          () => ctx.onOutcome("objective/" + goal.id, edit));
        line.append(edit);
      }
      panel.append(line);
    }
    monthGrid(ui, panel, results, ctx);
    decisions(ui, panel, moves, ctx);
    for (const move of moves) included.add(move);
    if (!scope || scope === goal.id) addFragment(ui, panel, goal, "escalation", ctx);
    group.append(panel);
    body.append(group);
  }
  decisions(ui, body, (report.decisions || []).filter(r => !included.has(r) && inScope(r, scope)), ctx);
}
