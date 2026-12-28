import {uiText} from "../shared/i18n.js";
import {obsidianOpenUrl} from "../shared/obsidian.js";
import {originalURL} from "../shared/note-links.js";
import {readinessLabel, resultURL} from "./gantt-okr-values.js";
import {recordedSpan} from "./gantt-rows.js";
import {progressText, progressValue, dateLabels, timelineDates, dateRangeText, dateText, dayOf, terminalState} from "./gantt-axis.js";
import {byline, readinessText} from "./gantt-detail-text.js";
import {planScopeLabel} from "./gantt-scope.js";

export function cardLinks(ui, root) {
  return function markdownLink(name, path, source, line, subpath) {
    const href = obsidianOpenUrl({root, path, subpath});
    return ui.link(name, href, "text-link");
  };
}

export function evidenceLink(ui, root, source, label) {
  if (!source?.path || source.unavailable || source.available === false) return null;
  let href;
  if (source.path.startsWith("Sources/")) {
    if (!source.id || !source.line) return null;
    href = originalURL(source.path, source.line, source.id);
    if (!href) return null;
    label = uiText("Открыть оригинал");
  } else {
    if (!source.href) return null;
    let url;
    try { url = new URL(source.href, location.href); } catch { return null; }
    if (url.origin !== location.origin || !url.pathname.startsWith("/source/")) return null;
    href = url.href;
  }
  const a = ui.link(label || uiText("Проверить источник ↗"), href, "text-link");
  a.target = "_blank";
  a.rel = "noopener";
  return a;
}

export function evidence(ui, root, entry) {
  const {node} = ui;
  const sources = node("div", "gantt-evidence");
  for (const source of entry.sources || []) {
    if (!source?.path) {
      sources.append(node("p", "gantt-byline", uiText("Исходная строка недоступна.")));
      continue;
    }
    const details = node("details");
    const name = source.path.startsWith("Sources/Originals/") ? uiText("Оригинал") : source.path.split("/").pop().replace(/\.md$/i, "");
    const summary = node("summary", "", name + uiText(" · строка ") + source.line);
    summary.title = source.path;
    details.append(summary);
    if (source.quote) details.append(node("blockquote", "", source.quote));
    if (source.unavailable) details.append(node("p", "gantt-byline", uiText("Исходная строка недоступна.")));
    const a = evidenceLink(ui, root, source);
    if (a) details.append(a);
    sources.append(details);
  }
  return sources;
}

function appendResultFacts(ui, measures, group, settings) {
  if (settings.draftShowMode ?? settings.plan?.draftShowMode) return;
  const {node} = ui;
  const progress = group.progress;
  if (progress?.value == null) return;
  const display = (value, estimate) => (estimate ? "≈" : "") + progressText(value);
  const fact = (name, value) => measures.append(node("dt", "", name), node("dd", "", value));
  const basis = progress.readinessBasis;
  const label = basis ? readinessLabel(basis) : group.kind === "plan" ? uiText("Готовность плана") : uiText("Готовность работ");
  const score = display(progress.value, progress.hasEstimates);
  fact(label, basis?.endsWith("Estimate") ? score + " · " + uiText("Не все метрики можно рассчитать") : score);
  if (progress.childValue == null) return;
  const result = group.kind === "key_result";
  fact(result ? uiText("По инициативам") : uiText("По ключевым результатам"),
    display(progress.childValue, progress.childHasEstimates));
  if (!result || progressValue(progress.value) !== 100 || progressValue(progress.childValue) === 100) return;
  const taskIds = settings.plan.objectives?.flatMap(goal => goal.results).find(row => row.id === group.id)?.taskIds || [];
  const pending = group.rows.filter(row => row.kind === "task" && taskIds.includes(row.id) &&
    !row.exclusion && !terminalState(row) && (progressValue(row.readiness?.value) ?? 100) < 100);
  if (!pending.length) return;
  const list = node("dd", "gantt-pending-initiatives");
  for (const row of pending) {
    const text = row.title + " · " + display(row.readiness.value, row.readiness.kind === "estimate");
    list.append(ui.button(text, "gantt-action", () => settings.selectMember(row.id)));
  }
  measures.append(node("dt", "", uiText("Инициативы ниже 100%")), list);
}

export function appendGroupFacts(ui, facts, {group, readOnly, cardActions, settings, work = null}) {
  const {node, button, link} = ui;
  const measures = node("dl", "gantt-facts");
  appendResultFacts(ui, measures, group, settings);
  if (!work) measures.append(node("dt", "", uiText("Работ в составе")), node("dd", "", String(group.rows.length)));
  const span = recordedSpan(group.rows);
  if (span) measures.append(node("dt", "", uiText("Даты работ")), node("dd", "", dateRangeText(span.start, span.end)));
  const actions = work ? node("div", "work-tools") : cardActions;
  if (group.kind === "key_result") {
    const dp = settings.plan?.draftParam;
    const withDraft = href => dp === "1" || dp === "0" ? href + (href.includes("?") ? "&" : "?") + "draft=" + dp : href;
    actions.append(link(uiText("Критерии и замеры"), withDraft(resultURL(group.id, settings.plan.id)), "text-link"));
    if (!readOnly && !settings.presenting) actions.append(link(uiText("Инициативы и веса"),
      withDraft(resultURL(group.id, settings.plan.id, "initiatives")), "text-link"));
  }
  facts.append(measures, cardActions);
  if (group.rows.length) {
    const members = node("details", "gantt-members");
    members.append(node("summary", "", uiText("Работы в составе") + (work ? " · " + group.rows.length : "")));
    members.addEventListener("toggle", () => {
      if (!members.open || members.querySelector("ul")) return;
      const list = node("ul");
      for (const item of group.rows) {
        const line = node("li");
        if (item.missing && !readOnly) line.append(node("span", "gantt-context", item.title || uiText("Карточка недоступна")));
        else line.append(button(item.title || item.id, "gantt-action", () => settings.selectMember(item.id)));
        list.append(line);
      }
      members.append(list);
    });
    (work || facts).append(members);
  } else if (work) work.append(node("p", "gantt-context", uiText("В составе нет отдельных работ.")));
  if (work) work.append(actions);
  return actions;
}

function appendScheduleHistory(ui, facts, {task, detailLabels, root}) {
  const {node} = ui;
  const recorded = ["start", "baseline", "due", "forecast", "completed"].filter(field => task[field] && task[field + "Line"]);
  const planned = (task.history || []).filter(change => ["start", "baseline"].includes(change.field));
  const history = [...planned, ...(task.scheduleHistory || [])].sort((a, b) => (b.updated || "").localeCompare(a.updated || ""));
  if (!recorded.length && !history.length) return;
  const basis = node("details", "gantt-schedule-history");
  basis.append(node("summary", "", uiText("Основания дат")));
  for (const field of recorded) {
    basis.append(node("p", "", detailLabels[field] + " · " + task.path + uiText(" · строка ") + task[field + "Line"]));
  }
  if (history.length) {
    const title = task.historyTotal > task.history?.length || task.scheduleHistoryTotal > task.scheduleHistory?.length
      ? uiText("Последние изменения · ") + history.length : uiText("История изменений");
    basis.append(node("strong", "", title));
  }
  for (const change of history) {
    const article = node("article");
    article.append(node("strong", "", timelineDates[change.field] + " · " + dateText(change.before) + " → " + dateText(change.after)));
    const author = byline({author: change.actor, updated: change.updated});
    if (author) article.append(node("p", "gantt-byline", author));
    if (change.reason) article.append(node("p", "", change.reason));
    article.append(evidence(ui, root, change));
    basis.append(article);
  }
  facts.append(basis);
}

export function appendTaskFacts(ui, facts, {task, root, readOnly, milestone, cardActions, settings, prose, onEditReadiness, onEditDates, onOpenScenario}) {
  const {node, button, link, api, notice} = ui;
  const dates = node("dl", "gantt-facts");
  const state = task.readiness;
  const draftShowMode = Boolean(settings.draftShowMode ?? settings.plan?.draftShowMode);
  const readiness = node("dd", "", readinessText(state, draftShowMode));
  let editReadiness = null;
  if (!readOnly && !draftShowMode) {
    editReadiness = button(state?.value != null ? uiText("Изменить") : uiText("Указать"), "gantt-action gantt-readiness-edit",
      () => onEditReadiness(editReadiness));
    editReadiness.setAttribute("aria-label", uiText("Изменить готовность"));
    readiness.append(editReadiness);
  }
  if (!draftShowMode && (state?.reason || state?.source)) {
    const basis = node("details", "gantt-schedule-history");
    basis.append(node("summary", "", uiText("Основание готовности")));
    if (state.reason) basis.append(prose(state.reason, "gantt-event-text"));
    if (state.source) basis.append(evidence(ui, root, {sources: [state.source]}));
    readiness.append(basis);
  }
  dates.append(node("dt", "", uiText("Готовность")), readiness);
  if (task.resolution && typeof task.resolution === "object") {
    const resLabel = task.resolution.status === "accepted_by_stakeholder"
      ? uiText("Принято заказчиком (100% в ОКР)")
      : task.resolution.status === "cancelled"
        ? uiText("Отменено (вне расчёта ОКР)")
        : uiText("Закрыто по замерам");
    const resCell = node("dd", "", resLabel);
    if (task.resolution.reason || task.resolution.source) {
      const resBasis = node("details", "gantt-schedule-history");
      resBasis.append(node("summary", "", uiText("Основание решения")));
      if (task.resolution.reason) resBasis.append(prose(task.resolution.reason, "gantt-event-text"));
      if (task.resolution.source) resBasis.append(evidence(ui, root, {sources: [task.resolution.source]}));
      resCell.append(resBasis);
    }
    dates.append(node("dt", "", uiText("Приёмка / статус")), resCell);
  }
  const detailLabels = task.baseline ? timelineDates : dateLabels;
  for (const [field, label] of Object.entries(detailLabels)) {
    if (field === "start" && milestone) continue;
    const value = node("dd", task[field] ? "" : "gantt-missing-date", task[field] ? dateText(task[field]) : uiText("Нет даты"));
    const schedule = settings.row || task;
    if (field === "due" && schedule.previousDue && task.due && !schedule.dueCorrection) {
      value.textContent = dateText(schedule.previousDue) + " → " + dateText(task.due);
      const note = [schedule.dueChangedOn && dateText(schedule.dueChangedOn), schedule.dueReason].filter(Boolean);
      if (note.length) value.append(node("small", "gantt-difference", note.join(" · ")));
    }
    const day = dayOf(task[field]), due = dayOf(task.due);
    if (day !== null && due !== null && (field === "forecast" || field === "completed")) {
      const delta = day - due;
      const difference = !delta ? uiText("Совпадает со сроком") : (delta > 0 ? uiText("Позже на ") : uiText("Раньше на ")) + Math.abs(delta) + uiText(" дн.");
      value.append(node("small", "gantt-difference", difference));
    }
    const baseline = dayOf(task.baseline);
    if (field === "forecast" && day !== null && baseline !== null) {
      const days = day - baseline;
      const offset = days > 0 ? "+" + days : String(days);
      value.append(node("small", "gantt-difference", uiText("От базовой даты · ") + offset + uiText(" дн.")));
    }
    dates.append(node("dt", "", label), value);
  }
  const editDate = button(uiText("Изменить даты"), "gantt-action", () => onEditDates());
  const dateActions = node("div", "gantt-date-actions");
  const scenario = button(uiText("Что если…"), "gantt-action", () => onOpenScenario(scenario));
  dateActions.append(editDate);
  if (!terminalState(task)) dateActions.append(scenario);
  facts.append(dates, dateActions, cardActions);
  if (settings.plan.scope === "project") {
    const plans = node("details", "gantt-members");
    const links = node("div", "gantt-plan-links");
    plans.append(node("summary", "", uiText("Участие работы в планах")), links);
    let loaded = false;
    plans.addEventListener("toggle", async () => {
      if (!plans.open || loaded) return;
      loaded = true;
      links.textContent = uiText("Загружаем планы…");
      try {
        const data = await api("plan/task-location?id=" + encodeURIComponent(task.id));
        links.replaceChildren(node("p", "gantt-context", data.plans.length ?
          uiText("Откройте период, чтобы изменить участие работы в расчёте ОКР.") : uiText("Работа пока не входит в активные планы.")));
        for (const period of data.plans) links.append(link(period.title, settings.urlFor(period.id, task.id), "text-link"));
      } catch (error) { loaded = false; links.replaceChildren(notice(error.message)); }
    });
    facts.append(plans);
  }
  appendScheduleHistory(ui, facts, {task, detailLabels, root});
  return {editReadiness, editDate};
}

export function appendParticipationScope(ui, facts, settings) {
  if (!settings.exclusion && !settings.scopeButton && !settings.membershipButton) return;
  const participation = ui.node("div", "gantt-row-scope");
  if (settings.exclusion) participation.append(ui.node("p", "gantt-scope-label", planScopeLabel(settings.exclusion)));
  if (settings.scopeButton) participation.append(settings.scopeButton);
  if (settings.membershipButton) participation.append(settings.membershipButton);
  facts.append(participation);
}
