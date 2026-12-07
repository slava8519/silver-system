import {uiLocale, uiText} from "./workspace-language.js";
import {obsidianOpenUrl} from "./shared/obsidian.js";
import {resultURL} from "./gantt-okr-values.js";
import {recordedSpan} from "./gantt-rows.js";
import {progressText, dateLabels, dateText, dayOf} from "./gantt-axis.js";
import {readinessText} from "./gantt-detail-text.js";
import {planScopeLabel} from "./gantt-scope.js";

export function authorText(entry) {
  if (!entry) return "";
  if (entry.acceptedByOwner) return uiText("ИИ · принято владельцем");
  if (entry.author === "ai") return uiText("ИИ");
  if (entry.manual || entry.author === "manual") return uiText("Вручную");
  return "";
}

export function cardLinks(ui, root) {
  return function markdownLink(name, path, source, line, subpath) {
    const href = obsidianOpenUrl({root, path, subpath});
    return ui.link(name, href, "text-link");
  };
}

export function evidenceLink(ui, root, source, label) {
  if (source.unavailable) return null;
  let href;
  if (source.path.startsWith("Sources/Originals/")) {
    const match = /^Sources\/Originals\/([a-f0-9]{64})\.(?:md|txt)$/.exec(source.path);
    if (!match || source.id !== match[1] || !Number.isSafeInteger(source.line) || source.line < 1) return null;
    href = `/original/${source.id}?start=${source.line}`;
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

export function byline(entry) {
  const parts = [authorText(entry)];
  if (entry.updated) {
    const stamp = new Date(entry.updated);
    if (!Number.isNaN(stamp.valueOf())) parts.push(stamp.toLocaleDateString(uiLocale, {day: "numeric", month: "short", year: "numeric"}));
  }
  return parts.filter(Boolean).join(" · ");
}

export function evidence(ui, root, entry) {
  const {node} = ui;
  const sources = node("div", "gantt-evidence");
  for (const source of entry.sources || []) {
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

export function appendGroupFacts(ui, facts, {group, readOnly, cardActions, settings}) {
  const {node, button, link} = ui;
  facts.append(node("p", "gantt-context", readOnly ? group.label + uiText(" · снимок плана") : group.label));
  const measures = node("dl", "gantt-facts");
  if (group.progress?.value != null) {
    const value = (group.progress.hasEstimates ? "≈" : "") + progressText(group.progress.value);
    measures.append(node("dt", "", uiText("Готовность работ")), node("dd", "", value));
  }
  measures.append(node("dt", "", uiText("Работ в составе")), node("dd", "", String(group.rows.length)));
  const span = recordedSpan(group.rows);
  if (span) measures.append(node("dt", "", uiText("Даты работ")), node("dd", "", dateText(span.start) + " — " + dateText(span.end)));
  if (group.kind === "key_result") cardActions.append(link(uiText("Критерии и замеры"), resultURL(group.id, settings.plan.id), "text-link"));
  facts.append(measures, cardActions);
  if (group.rows.length) {
    const members = node("details", "gantt-members");
    members.append(node("summary", "", uiText("Работы в составе")));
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
    facts.append(members);
  }
}

function appendScheduleHistory(ui, facts, {task, detailLabels, root}) {
  const {node} = ui;
  const recorded = ["baseline", "due", "forecast", "completed"].filter(field => task[field] && task[field + "Line"]);
  if (!recorded.length && !task.scheduleHistory?.length) return;
  const basis = node("details", "gantt-schedule-history");
  basis.append(node("summary", "", uiText("Основания дат")));
  for (const field of recorded) {
    basis.append(node("p", "", detailLabels[field] + " · " + task.path + uiText(" · строка ") + task[field + "Line"]));
  }
  if (task.scheduleHistory?.length) {
    const shown = task.scheduleHistory.length;
    const title = shown < task.scheduleHistoryTotal ? uiText("Последние изменения · ") + shown + uiText(" из ") + task.scheduleHistoryTotal : uiText("История изменений");
    basis.append(node("strong", "", title));
  }
  for (const change of task.scheduleHistory || []) {
    const article = node("article");
    article.append(node("strong", "", dateLabels[change.field] + " · " + dateText(change.before) + " → " + dateText(change.after)));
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
  const readiness = node("dd", "", readinessText(state));
  let editReadiness = null;
  if (!readOnly) {
    editReadiness = button(state?.value != null ? uiText("Изменить") : uiText("Указать"), "gantt-action gantt-readiness-edit",
      () => onEditReadiness(editReadiness));
    editReadiness.setAttribute("aria-label", uiText("Изменить готовность"));
    readiness.append(editReadiness);
  }
  if (state?.reason || state?.source) {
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
  const detailLabels = task.baseline
    ? {start: dateLabels.start, baseline: uiText("Базовая дата плана"), ...dateLabels}
    : dateLabels;
  for (const [field, label] of Object.entries(detailLabels)) {
    if (field === "start" && milestone) continue;
    const value = node("dd", task[field] ? "" : "gantt-missing-date", task[field] ? dateText(task[field]) : uiText("Нет даты"));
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
  if (!task.completed) dateActions.append(scenario);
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
  if (!settings.exclusion && !settings.scopeButton) return;
  const participation = ui.node("div", "gantt-row-scope");
  if (settings.exclusion) participation.append(ui.node("p", "gantt-scope-label", planScopeLabel(settings.exclusion)));
  if (settings.scopeButton) participation.append(settings.scopeButton);
  facts.append(participation);
}
