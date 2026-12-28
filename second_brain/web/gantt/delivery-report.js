import {uiText} from "../shared/i18n.js";
import {appendGroupLabel, goalProgress, openQuickMeasureModal} from "./gantt-board.js";
import {appendOutcome, compositionText, decisionText, deliveryLabel, monthCaption} from "./gantt-outcomes.js";
import {appendCaption, appendMetricFacts} from "./metric-caption.js";
import {addFragment} from "./delivery-fragment.js";
import {evidence} from "./gantt-detail-facts.js";
import {krTypeBadge, renderMonthlyMetricBand, renderQuarterlyMetricBand, resolveKrKind} from "./delivery-metric-band.js";
import {objectiveEditor, openKrForm, openOkrDeleteModal, openOkrMoveModal, openWeightModal, wordingButton} from "./gantt-okr-forms.js";

function readiness(ui, title, row, goal = false, ctx = {}) {
  if (ctx.draftShowMode) {
    title.append(ui.node("span", "delivery-neutral", goal && !row.planned ? "—" : uiText("Запланировано")));
    return;
  }
  const val = row.readiness !== undefined ? row.readiness : row.workReadiness;
  const est = row.readiness !== undefined ? row.hasEstimates : row.workEstimated;
  if (ctx.preQuarter && !row.outcome?.completed && !row.outcome?.confirmedOnTime &&
      (row.planned || (val == null && resolveKrKind(row) === "deadline") || (val != null && val !== "" && Number(val) === 0 && est !== false))) {
    title.append(ui.node("span", "delivery-neutral", uiText("Запланировано")));
    return;
  }
  const progress = goalProgress(ui.node, val, est,
    goal ? "period-progress period-objective-progress" : "period-progress period-result-progress");
  if (progress) {
    progress.title = row.readinessBasis && ctx.readinessLabel ? ctx.readinessLabel(row.readinessBasis) : uiText("Готовность работ");
    progress.setAttribute("aria-label", progress.title + " · " + progress.textContent);
    title.append(progress);
  } else if (row.planned) title.append(ui.node("span", "delivery-neutral", uiText("Запланировано")));
  else if (goal) title.append(ui.node("span", "delivery-neutral", "—"));
}

function linkToPlan(ui, data, result, ctx) {
  const query = new URLSearchParams({okr:result.id, asOf:data.asOf});
  if (data.metricMonth) query.set("metricMonth", data.metricMonth);
  if (ctx?.draftParam === "1" || ctx?.draftParam === "0") query.set("draft", ctx.draftParam);
  return ui.link(uiText("Гант"), "#plan/" + encodeURIComponent(data.id) + "?" + query, "text-link delivery-chart-link");
}

function resultURLWithDraft(ctx) {
  return (id, planId, section) => {
    const params = new URLSearchParams();
    if (planId) params.set("plan", planId);
    if (section) params.set("section", section);
    if (ctx.draftParam === "1" || ctx.draftParam === "0") params.set("draft", ctx.draftParam);
    return "#okr/" + encodeURIComponent(id) + (params.size ? "?" + params : "");
  };
}

function reading(ui, card, metric, parentTitle, presenting, draftShowMode = false) {
  if (draftShowMode) {
    const row = ui.node("div", "period-reading");
    row.append(ui.node("span", "", metric.shortLabel || metric.title), ui.node("span", "delivery-neutral", uiText("Запланировано")));
    card.append(row);
    return;
  }
  const row = ui.node(presenting ? "div" : "details", "period-reading");
  const caption = ui.node(presenting ? "div" : "summary");
  appendCaption(ui, caption, metric, parentTitle, {compact: true});
  row.append(caption);
  if (!presenting) {
    const details = ui.node("div", "metric-proof");
    details.append(ui.node("b", "", metric.title));
    appendMetricFacts(ui, details, metric);
    row.append(details);
  }
  card.append(row);
}

function goalMetricsStrip(ui, panel, goal, ctx) {
  if (!goal.metrics?.length) return;
  const strip = ui.node("div", "delivery-goal-metrics");
  for (const metric of goal.metrics) reading(ui, strip, metric, goal.title, ctx.presenting, ctx.draftShowMode);
  panel.append(strip);
}

async function reorderReport(ui, report, kind, ownerId, list, id, delta, onReload) {
  const idx = list.findIndex(r => r.id === id);
  const nextIdx = idx + delta;
  if (idx < 0 || nextIdx < 0 || nextIdx >= list.length) return;
  const ids = list.map(r => r.id);
  [ids[idx], ids[nextIdx]] = [ids[nextIdx], ids[idx]];
  await ui.api("plan/okr/order", kind === "objective"
    ? {id: report.id, revision: report.planRevision || report.revision, objectiveOrder: ids}
    : {id: report.id, revision: report.planRevision || report.revision, objectiveId: ownerId, resultOrder: ids});
  await onReload?.();
}

function appendKrEditActions(ui, host, goal, result, bandList, ctx) {
  if (!ctx.editing || ctx.presenting || ctx.report.readOnly || ctx.report.snapshotId) return;
  const bar = ui.node("div", "delivery-band-actions");
  const {report, onReload} = ctx;
  const idx = bandList.findIndex(r => r.id === result.id);
  const loadFresh = async () => Promise.all([
    ui.api("plan?id=" + encodeURIComponent(report.id)),
    ui.api("plan/okr?id=" + encodeURIComponent(result.id)),
    ui.api("plan/okr-options"),
  ]);
  bar.append(
    ui.button(uiText("Редактировать"), "period-edit", async e => {
      const trigger = e.currentTarget;
      const [plan, card, opts] = await loadFresh();
      openKrForm(ui, {plan, objectives: plan.objectives || report.objectives, tasks: opts.tasks || [], projects: opts.projects || [], result: card, trigger, done: onReload});
    }),
  );
  if (resolveKrKind(result) !== "deadline") {
    const edit = ui.button(uiText("Тип результата и срок"), "period-edit period-outcome-edit",
      () => ctx.onOutcome?.("result/" + result.id, edit));
    edit.setAttribute("aria-label", uiText("Тип результата и срок") + " · " + result.title);
    edit.setAttribute("aria-haspopup", "dialog");
    bar.append(edit);
  }
  bar.append(
    ui.button(uiText("Перенести"), "period-edit", async e => {
      const trigger = e.currentTarget;
      const [plan, card] = await Promise.all([ui.api("plan?id=" + encodeURIComponent(report.id)), ui.api("plan/okr?id=" + encodeURIComponent(result.id))]);
      openOkrMoveModal(ui, {plan, result: card, objectives: plan.objectives || report.objectives, trigger, done: onReload});
    }),
  );
  if (idx > 0) bar.append(ui.button("↑", "period-edit", () => reorderReport(ui, report, "key_result", goal.id, bandList, result.id, -1, onReload)));
  if (idx >= 0 && idx < bandList.length - 1) bar.append(ui.button("↓", "period-edit", () => reorderReport(ui, report, "key_result", goal.id, bandList, result.id, 1, onReload)));
  bar.append(ui.button(uiText("Удалить"), "period-edit", async e => {
    const trigger = e.currentTarget;
    const [plan, card] = await Promise.all([ui.api("plan?id=" + encodeURIComponent(report.id)), ui.api("plan/okr?id=" + encodeURIComponent(result.id))]);
    openOkrDeleteModal(ui, {kind: "key_result", item: card, plan, objectives: plan.objectives || report.objectives, trigger, done: onReload});
  }));
  host.append(bar);
}

function appendGoalEditActions(ui, panel, goal, ctx) {
  if (!ctx.editing || ctx.presenting || ctx.report.readOnly || ctx.report.snapshotId) return;
  const {report, onReload} = ctx;
  const bar = ui.node("div", "delivery-band-actions");
  const idx = report.objectives.findIndex(o => o.id === goal.id);
  const renameBtn = wordingButton(ui, {id: goal.id, title: goal.title, revision: goal.revision || report.planRevision}, "objective", onReload);
  renameBtn.className = "period-edit";
  renameBtn.textContent = uiText("Переименовать");
  bar.append(
    ui.button(uiText("+ КР"), "period-edit", async e => {
      const trigger = e.currentTarget;
      const [plan, opts] = await Promise.all([ui.api("plan?id=" + encodeURIComponent(report.id)), ui.api("plan/okr-options")]);
      openKrForm(ui, {plan, objectives: plan.objectives || report.objectives, tasks: opts.tasks || [], projects: opts.projects || [], objectiveId: goal.id, trigger, done: onReload});
    }),
  );
  if (goal.results.length) {
    bar.append(ui.button(uiText("Веса КР"), "period-edit", e => openWeightModal(ui, {
      scope: "objective", ownerId: goal.id, title: goal.title, items: goal.results,
      revision: report.planRevision || report.revision, trigger: e.currentTarget, onSaved: onReload,
    })));
  }
  bar.append(renameBtn);
  if (idx > 0) bar.append(ui.button("↑", "period-edit", () => reorderReport(ui, report, "objective", null, report.objectives, goal.id, -1, onReload)));
  if (idx >= 0 && idx < report.objectives.length - 1) bar.append(ui.button("↓", "period-edit", () => reorderReport(ui, report, "objective", null, report.objectives, goal.id, 1, onReload)));
  bar.append(ui.button(uiText("Удалить"), "period-edit", async e => {
    const trigger = e.currentTarget;
    const plan = await ui.api("plan?id=" + encodeURIComponent(report.id));
    const fullGoal = plan.objectives?.find(o => o.id === goal.id) || goal;
    openOkrDeleteModal(ui, {kind: "objective", item: {...fullGoal, revision: fullGoal.revision || plan.revision}, plan, objectives: plan.objectives || report.objectives, trigger, done: onReload});
  }));
  panel.append(bar);
}

function addCard(ui, parent, result, goal, deadlineList, ctx) {
  const {node, button} = ui;
  const card = node("section", "period-result delivery-card kr-kind-deadline");
  card.dataset.result = result.id;
  const heading = node("h3", "gantt-result");
  heading.append(krTypeBadge(ui, result, result.weight), " ");
  appendGroupLabel(node, heading, "result", result.title);
  readiness(ui, heading, result, false, ctx);
  card.append(heading);
  const due = node("div", "delivery-due");
  const outcome = result.outcome || {};
  if (result.outcome && (!outcome.dueMonth || (!ctx.draftShowMode && (outcome.completed || outcome.confirmedOnTime)))) {
    appendOutcome(ui, due, ctx.draftShowMode ? {...outcome, completed: null, confirmedOnTime: false} : outcome, ctx.asOf);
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
    if (!ctx.report.snapshotId) due.append(linkToPlan(ui, ctx.report, result, ctx));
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
    if (metric.resolution?.status === "cancelled" || (ctx.presenting && metric.excluded)) continue;
    reading(ui, card, metric, result.title, ctx.presenting, ctx.draftShowMode);
  }
  appendKrEditActions(ui, card, goal, result, deadlineList, ctx);
  parent.append(card);
}

function monthGrid(ui, panel, goal, results, ctx) {
  if (!results.length) return;
  const {node} = ui;
  const grid = node("div", "period-months delivery-grid");
  const buckets = new Map();
  for (const month of ctx.report.months) {
    const box = node("section", "period-month" + (ctx.report.metricMonth === month ? " is-active-month" : ""));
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
      addCard(ui, buckets.get(month) || unknown, result, goal, results, ctx);
    } else {
      const text = [result.title, deliveryLabel(month), result.deliveryStatus === "proposed" ? uiText("На подтверждении") : ""]
        .filter(Boolean).join(" · ");
      const line = node("div", "delivery-reference");
      if (ctx.presenting || ctx.report.snapshotId || ctx.report.readOnly) line.textContent = text;
      else {
        const query = new URLSearchParams({tab:"report", okr:result.id, asOf:month + "-01"});
        if (ctx.draftParam === "1" || ctx.draftParam === "0") query.set("draft", ctx.draftParam);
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
      if (ctx.draftParam === "1" || ctx.draftParam === "0") params.set("draft", ctx.draftParam);
      line.append(ui.link(uiText("Гант"), "#plan/" + encodeURIComponent(ctx.report.id) + "?" + params, "text-link"));
    }
    if (!ctx.presenting && row.targetPlanId && row.targetPlanId !== ctx.report.id && !ctx.report.snapshotId) {
      const params = new URLSearchParams({okr:row.resultId});
      if (ctx.draftParam === "1" || ctx.draftParam === "0") params.set("draft", ctx.draftParam);
      line.append(ui.link(uiText("Перейти к плану"), "#plan/" + encodeURIComponent(row.targetPlanId) + "?" + params, "text-link"));
    }
    panel.append(line);
  }
}

function sortByDueIfRequested(list, orderMode) {
  if (orderMode !== "due") return list;
  const dueKey = r => r.outcome?.due || r.outcome?.dueMonth || r.outcome?.dueQuarter || r.outcome?.proposedMonth || r.deliveryMonth || "9999-99-99";
  return [...list].sort((a, b) => dueKey(a).localeCompare(dueKey(b)));
}

function createMeasureCallback(ui, report, ctx) {
  if (ctx.draftShowMode || ctx.presenting || report.readOnly || report.snapshotId || report.status === "closed") return null;
  return async ({result, criterion, month, trigger}) => {
    let target = result;
    if (!target.revision) {
      const card = await ui.api("plan/okr?id=" + encodeURIComponent(result.id));
      target = {...card, ...result, revision: card.revision, criteria: result.criteria || card.criteria};
    }
    openQuickMeasureModal(ui, {
      result: target, criterion, month: month || report.metricMonth || report.months?.[0] || "",
      today: report.asOf, trigger, onSaved: ctx.onReload,
    });
  };
}

function appendMetricOutcome(ui, card, result, report, ctx) {
  const outcome = result.outcome;
  if (!outcome) return;
  const hasMeta = Boolean(
    outcome.dueQuarter || outcome.previousDue || outcome.previousMonth || outcome.previousQuarter
    || outcome.due || outcome.dueMonth || outcome.proposedMonth,
  );
  if (!hasMeta) return;
  const sameQuarterOnly = outcome.dueQuarter === report.period
    && !outcome.due && !outcome.dueMonth && !outcome.proposedMonth
    && !outcome.previousDue && !outcome.previousMonth && !outcome.previousQuarter;
  if (sameQuarterOnly) return;
  const due = ui.node("div", "delivery-due");
  const shown = ctx.draftShowMode ? {...outcome, completed: null, confirmedOnTime: false} : outcome;
  if (appendOutcome(ui, due, shown, report.asOf) && due.children.length) {
    const head = card.querySelector(".delivery-band-head");
    if (head) head.after(due);
    else card.append(due);
  }
}

export function deliveryReport(ui, body, report, scope, folds, ctx) {
  const {node} = ui;
  ctx.report = report;
  const onMeasure = createMeasureCallback(ui, report, ctx);
  const resURL = resultURLWithDraft(ctx);
  if (ctx.editing && !ctx.presenting && !report.readOnly && !report.snapshotId) {
    const topBar = node("div", "delivery-band-actions");
    ui.api && topBar.append(ui.button(uiText("+ Цель"), "gantt-tool gantt-tool-accent", async e => {
      const trigger = e.currentTarget;
      const opts = await ui.api("plan/okr-options");
      const btn = objectiveEditor(ui, report.id, opts.directions || [], () => ctx.onReload?.(), report.title);
      trigger.replaceWith(btn);
      btn.click();
    }));
    if (topBar.children.length) body.append(topBar);
  }
  const bandCtx = {
    report, asOf: report.asOf, activeMonth: report.metricMonth, presenting: ctx.presenting,
    readOnly: report.readOnly, draftShowMode: ctx.draftShowMode, monthName: ctx.monthName,
    resultURL: resURL, onMeasure,
    onConfigureCriterion: ctx.editing ? async (res, trig) => {
      const [plan, card, opts] = await Promise.all([
        ui.api("plan?id=" + encodeURIComponent(report.id)),
        ui.api("plan/okr?id=" + encodeURIComponent(res.id)),
        ui.api("plan/okr-options"),
      ]);
      openKrForm(ui, {plan, objectives: plan.objectives || report.objectives, tasks: opts.tasks || [], projects: opts.projects || [], result: card, trigger: trig, done: ctx.onReload});
    } : null,
  };
  const included = new Set();
  let matchedAny = false;
  for (const goal of report.objectives) {
    const scoped = goal.results.filter(r => !scope || scope === goal.id || scope === r.id);
    const results = ctx.krKind ? scoped.filter(r => resolveKrKind(r) === ctx.krKind) : scoped;
    const moves = (report.decisions || []).filter(r => r.objectiveId === goal.id && inScope(r, scope));
    if (scope && scope !== goal.id && !results.length && !moves.length) continue;
    if (ctx.krKind && !results.length && !moves.length) continue;
    matchedAny = true;
    const group = node("section", "period-objective delivery-objective");
    const panel = node("div", "period-objective-content");
    const head = node("div", "period-objective-head");
    const title = node("h2");
    const heading = folds ? folds.add(goal.id, title, panel) : title;
    appendGroupLabel(node, heading, "objective", goal.title);
    readiness(ui, heading, goal, true, ctx);
    head.append(title);
    group.append(head);
    appendGoalEditActions(ui, panel, goal, ctx);
    if (!scope || scope === goal.id) addFragment(ui, panel, goal, "summary", ctx);
    const note = report.status !== "draft" && !ctx.draftShowMode ? compositionText(goal) : "";
    if (note) panel.append(node("p", "delivery-composition", note));
    goalMetricsStrip(ui, panel, goal, ctx);
    const redundantQuarter = goal.outcome && !goal.outcome.due && !goal.outcome.dueMonth &&
      !goal.outcome.completed && !goal.outcome.confirmedOnTime && goal.outcome.dueQuarter === report.period;
    if ((goal.outcome && !redundantQuarter) || ctx.editing) {
      const line = node("div", "period-readings");
      if (goal.outcome && !redundantQuarter) appendOutcome(ui, line, goal.outcome, report.asOf);
      if (ctx.editing) {
        const edit = ui.button(uiText("Тип результата и срок"), "period-edit period-outcome-edit",
          () => ctx.onOutcome("objective/" + goal.id, edit));
        line.append(edit);
      }
      if (line.children.length) panel.append(line);
    }
    const monthly = sortByDueIfRequested(results.filter(r => r.layoutBand === "monthly_metrics" || (!r.layoutBand && resolveKrKind(r) === "monthly_metric")), ctx.orderMode);
    const quarterly = sortByDueIfRequested(results.filter(r => r.layoutBand === "quarterly_metrics" || (!r.layoutBand && resolveKrKind(r) === "quarterly_metric")), ctx.orderMode);
    const deadline = sortByDueIfRequested(results.filter(r => !monthly.includes(r) && !quarterly.includes(r)), ctx.orderMode);
    for (const r of monthly) {
      const card = renderMonthlyMetricBand(ui, r, bandCtx);
      if (report.metricMonth) card.querySelector('.delivery-month-cell[data-month="' + report.metricMonth + '"]')?.classList.add("is-active-month");
      appendMetricOutcome(ui, card, r, report, ctx);
      appendKrEditActions(ui, card, goal, r, monthly, ctx);
      panel.append(card);
    }
    for (const r of quarterly) {
      const card = renderQuarterlyMetricBand(ui, r, bandCtx);
      appendMetricOutcome(ui, card, r, report, ctx);
      appendKrEditActions(ui, card, goal, r, quarterly, ctx);
      panel.append(card);
    }
    monthGrid(ui, panel, goal, deadline, ctx);
    decisions(ui, panel, moves, ctx);
    for (const move of moves) included.add(move);
    if (!scope || scope === goal.id) addFragment(ui, panel, goal, "escalation", ctx);
    group.append(panel);
    body.append(group);
  }
  if (ctx.krKind && !matchedAny) {
    const empty = node("div", "delivery-empty-filter");
    empty.append(node("p", "period-hint", uiText("Нет ключевых результатов выбранного типа.")));
    if (ctx.onResetKrKind) empty.append(ui.button(uiText("Сбросить фильтр"), "button button-secondary", ctx.onResetKrKind));
    body.append(empty);
  }
  decisions(ui, body, (report.decisions || []).filter(r => !included.has(r) && inScope(r, scope)), ctx);
}
