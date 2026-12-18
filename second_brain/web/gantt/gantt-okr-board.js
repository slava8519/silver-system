import {icon} from "../shared/icons.js";
import {uiText} from "../shared/i18n.js";
import {addPlanTask, membershipButton, planScopeButton, planScopeLabel} from "./gantt-scope.js";
import {archiveStamp, timestampDateText} from "./gantt-cycle.js";
import {objectiveEditor, resultEditor, rowActions, taskScope, wordingButton} from "./gantt-okr-forms.js";
import {
  aggregateReadiness, boardURL, checkOutcome, checkSummary, contributionPoints,
  effectiveWeightLabels, observationDateText, planName, primaryOf, quantity,
  reading, readiness, childrenReadiness, readinessLabel, resultURL, threshold, weightDescription,
} from "./gantt-okr-values.js";
import {initiativesPanel} from "./gantt-okr-detail.js";
import {mountOkrBoardSuggestions} from "./offplan-suggestions.js";

function renderNeedsReview(ui, {needsReview, taskRows, all, plan, planURL}) {
  const {node, link, counted} = ui;
  const review = node("details", "okr-extra-work okr-readiness-review");
  review.append(node("summary", "text-link", uiText("Сверить источники готовности · ") +
    counted(needsReview.length, [uiText("работа"), uiText("работы"), uiText("работ")])));
  const list = node("ul", "okr-work-list");
  for (const id of needsReview) {
    const task = taskRows.get(id);
    const item = node("li");
    item.append(link(task.title, planURL(plan.id, id), "text-link"));
    const source = task.readiness.source;
    item.append(node("small", "okr-sub", uiText("Источник недоступен · ") + source.path + uiText(" · строка ") + source.line));
    const results = all.filter(result => result.taskIds.includes(id));
    for (const result of results) {
      const contribution = task.exclusion || result.exclusion ? uiText("Исключено из расчёта") :
        result.progress?.contributions?.[id] == null ? uiText("Вклад пока не рассчитан") :
          (result.progress.childFormula ? uiText("Вклад в готовность работ") + " · " : uiText("Вклад ")) + contributionPoints(result.progress, id);
      const edge = node("small", "okr-sub", contribution + " · ");
      edge.append(link(result.title, resultURL(result.id, plan.id, "initiatives"), "text-link"));
      item.append(edge);
    }
    if (!results.length) item.append(node("small", "okr-sub", uiText("Работа вне расчёта КР")));
    list.append(item);
  }
  review.append(list);
  return review;
}

function renderEditActions(ui, {plan, row, kind, onRefresh}) {
  const isGoal = kind === "objective";
  return rowActions(ui, (isGoal ? uiText("Действия с целью «") : uiText("Действия с КР «")) + row.title + uiText("»"),
    wordingButton(ui, row, kind, () => onRefresh(uiText("Формулировка сохранена."), row.id)),
    planScopeButton(ui, {
      plan, kind, id: row.id, title: row.title, exclusion: row.exclusion,
      refresh: message => onRefresh(message, row.id),
    }));
}

function rowTools(ui, ctx, row, kind) {
  const {historical, plan, planURL, refresh} = ctx;
  const tools = ui.node("div", "okr-row-tools");
  const chart = ui.link(uiText("Гант"), planURL(plan.id, null, row.id), "okr-branch");
  chart.prepend(icon("chart", 14));
  chart.title = uiText("Перейти к Ганту") + " · " + row.title;
  chart.setAttribute("aria-label", chart.title);
  tools.append(chart);
  if (!historical) tools.append(renderEditActions(ui, {plan, row, kind, onRefresh: refresh}));
  return tools;
}

function readinessMeter(node, progress) {
  const meter = node("span", "okr-readiness-meter");
  const fill = node("span");
  fill.style.width = Number(progress.value) + "%";
  meter.append(fill);
  meter.setAttribute("aria-hidden", "true");
  return meter;
}

function renderResultRow(ui, ctx) {
  const {node, link, counted} = ui;
  const {
    body, objective, result, index, goal, labels, resultWeights,
    data, plan, historical, options, expanded, remember, refresh, taskRows, targetNodes, planURL,
  } = ctx;
  const row = body.insertRow();
  if (!index) row.append(goal);
  if (!result) {
    const empty = node("td", "okr-empty-cell", uiText("Ключевых результатов пока нет."));
    empty.colSpan = 4;
    row.append(empty);
    return;
  }
  const name = node("th", "okr-kr"); name.scope = "row";
  const a = link(result.title, resultURL(result.id, plan.id), "text-link");
  name.append(a); targetNodes.set(result.id, a); row.append(name);
  if (result.progress?.readinessBasis && result.progress.value != null) {
    const state = result.progress.awaitingAcceptance ? uiText("Ожидает приёмки") : readinessLabel(result.progress.readinessBasis);
    name.append(node("small", "okr-sub", state + " · " + (result.progress.hasEstimates ? "≈" : "") + readiness(result.progress)));
  }
  const weight = weightDescription(resultWeights, objective.progress, result.id, result.weight);
  const weightLine = node("small", "okr-sub okr-weight", uiText("Вес в цели · ") + weight.text);
  for (const note of [weight.baseNote, weight.precisionNote]) {
    if (note) weightLine.append(node("span", "okr-base-weight", note));
  }
  name.append(weightLine);
  if (result.exclusion) {
    name.classList.add("okr-excluded");
    name.append(node("small", "okr-scope-note", planScopeLabel(result.exclusion)));
  }
  name.append(rowTools(ui, ctx, result, "key_result"));
  const cell = (colIndex, value) => {
    const td = node("td", "", value); td.dataset.label = labels[colIndex]; row.append(td); return td;
  };
  const current = cell(2, "");
  const primary = primaryOf(result);
  const latest = primary?.measurement || result.measurement;
  const empty = historical ? uiText("В снимке нет данных о проверке")
    : result.unit ? uiText("Замер ещё не внесён") : uiText("Критерии не заданы");
  const deadline = result.outcome?.mode === "deadline";
  const summary = deadline ? uiText("Сдача к сроку") : checkSummary(result) || (latest ? uiText("Подробнее о замере") : empty);
  const criteriaLink = link(summary, resultURL(result.id, plan.id, "criteria"), "text-link");
  criteriaLink.setAttribute("aria-label", summary + uiText(". Критерии и измерения · ") + result.title);
  current.append(criteriaLink);
  const outcome = !deadline && checkOutcome(result);
  if (outcome) current.append(node("small", "okr-sub", outcome));
  if (!deadline && latest) current.append(node("small", "okr-sub", uiText("Замер · ") + reading(result) + " · " + observationDateText(latest.date)));
  else if (!deadline && primary?.baseline) current.append(node("small", "okr-sub",
    uiText("Исходно · ") + quantity(primary.baseline.value, primary.unit) + " · " + observationDateText(primary.baseline.date)));
  cell(3, deadline ? "—" : threshold(result));
  const work = cell(4, "");
  const count = counted(result.taskIds.length, [uiText("инициатива"), uiText("инициативы"), uiText("инициатив")]);
  const panelId = "okr-initiatives-" + encodeURIComponent(result.id);
  let detail;
  const toggle = ui.button(count, "okr-expand", () => {
    if (expanded.has(result.id)) expanded.delete(result.id);
    else expanded.add(result.id);
    remember();
    showPanel();
  });
  toggle.setAttribute("aria-controls", panelId);
  work.append(toggle);
  const initiatives = childrenReadiness(result.progress);
  if (initiatives?.value != null) {
    work.append(readinessMeter(node, initiatives),
      node("small", "okr-sub", readiness(initiatives) + (initiatives.hasEstimates ? uiText(" с оценками") : "")));
  }
  function showPanel() {
    const open = expanded.has(result.id);
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-label", (open ? uiText("Свернуть") : uiText("Раскрыть")) + uiText(" инициативы · ") + result.title);
    if (open && !detail) {
      detail = node("tr", "okr-expanded-row");
      const td = node("td"); td.colSpan = 4;
      const rows = result.taskIds.map(id => taskRows.get(id) || {id, missing: true});
      const panel = initiativesPanel(ui, {...result, root: data.root}, rows, plan, historical, options, planURL,
        message => refresh(message, panelId), true);
      panel.id = panelId; td.append(panel); detail.append(td);
      row.after(detail); goal.rowSpan += 1;
      targetNodes.set(panelId, toggle);
    } else if (!open && detail) {
      detail.remove(); detail = null; goal.rowSpan -= 1;
      targetNodes.delete(panelId);
    }
  }
  showPanel();
}

function renderObjectivesTable(ui, ctx) {
  const {node} = ui;
  const {data, targetNodes} = ctx;
  const table = node("table", "okr-table");
  const caption = node("caption", "okr-sr", uiText("Цели периода, ключевые результаты, факты, условия и готовность инициатив"));
  const labels = [uiText("Цель"), uiText("Ключевой результат"), uiText("Проверка КР"), uiText("Порог"), uiText("Инициативы")];
  const header = table.createTHead().insertRow();
  for (const label of labels) { const cell = node("th", "", label); cell.scope = "col"; header.append(cell); }
  table.prepend(caption);
  const goalWeights = effectiveWeightLabels(data.progress);
  for (const objective of data.objectives) {
    const resultWeights = effectiveWeightLabels(objective.progress);
    const body = table.createTBody();
    const goal = node("th", "okr-goal"); goal.scope = "rowgroup"; goal.rowSpan = Math.max(1, objective.results.length);
    const title = node("span", "okr-goal-name", objective.title); title.tabIndex = -1;
    const goalSummary = node("div", "okr-goal-summary"); goal.append(goalSummary);
    goalSummary.append(title); targetNodes.set(objective.id, title);
    if (goalWeights.has(objective.id)) {
      const weight = weightDescription(goalWeights, data.progress, objective.id);
      const line = node("small", "okr-sub", uiText("Вес в плане · ") + weight.text);
      if (weight.precisionNote) line.append(node("span", "okr-base-weight", weight.precisionNote));
      goalSummary.append(line);
    }
    if (objective.directionTitle) goalSummary.append(node("small", "okr-sub", objective.directionTitle));
    if (objective.progress?.value != null) {
      const state = objective.progress.awaitingAcceptance ? uiText("Ожидает приёмки") :
        objective.progress.readinessBasis ? readinessLabel(objective.progress.readinessBasis) : null;
      goalSummary.append(readinessMeter(node, objective.progress),
        node("small", "okr-sub", (state ? state + " · " : uiText("Готовность ")) + aggregateReadiness(objective.progress)
          + (objective.progress.hasEstimates ? uiText(" с оценками") : "")));
    }
    if (objective.exclusion) {
      goal.classList.add("okr-excluded");
      goalSummary.append(node("small", "okr-scope-note", planScopeLabel(objective.exclusion)));
    }
    goalSummary.append(rowTools(ui, ctx, objective, "objective"));
    for (const [index, result] of (objective.results.length ? objective.results : [null]).entries()) {
      renderResultRow(ui, {...ctx, body, objective, result, index, goal, labels, resultWeights});
    }
  }
  return table;
}

function renderUnlinkedTasks(ui, {data, plan, planURL, refresh}) {
  const {node, link} = ui;
  const box = node("details", "okr-extra-work");
  const rows = new Map(data.items.map(row => [row.id, row]));
  box.append(node("summary", "text-link", uiText("Работы периода без связи с КР · ") + data.gaps.unlinkedTaskIds.length));
  const list = node("ul", "okr-work-list");
  for (const id of data.gaps.unlinkedTaskIds) {
    const row = rows.get(id); const li = node("li");
    if (row && !row.missing) {
      const title = link(row.title, planURL(plan.id, id), "text-link");
      li.append(title, node("small", "okr-sub", taskScope(row)));
      if (row.exclusion) {
        li.classList.add("okr-excluded");
        li.append(node("small", "okr-scope-note", planScopeLabel(row.exclusion)));
      }
      if (!data.historical) li.append(rowActions(ui, uiText("Действия") + " · " + row.title,
        planScopeButton(ui, {plan, kind:"task", id, title:row.title, exclusion:row.exclusion, refresh}),
        membershipButton(ui, plan, row, refresh)));
    } else li.textContent = uiText("Карточка задачи недоступна · ") + id;
    list.append(li);
  }
  box.append(list);
  return box;
}

function drawBoard(ctx, data, message = "", focusId) {
  const {ui, view, catalogTitle, getOptions, expanded, remember, refresh, planURL} = ctx;
  if (!view.isConnected) return;
  const {node, link, labelled, option, pageHead, counted} = ui;
  const {objectives} = data;
  const plan = {...data.plan, objectives, items:data.items};
  const historical = data.historical;
  const options = getOptions();
  const chooser = node("select");
  for (const entry of options.plans) chooser.append(option(entry.id, planName(entry)));
  chooser.value = plan.id;
  chooser.addEventListener("change", () => ui.go(boardURL(chooser.value)));
  const chart = link(uiText("Общий Гант плана"), planURL(plan.id), "button button-primary");
  chart.prepend(icon("chart", 16));
  const head = pageHead(catalogTitle, plan.title, labelled(uiText("План или период"), chooser), chart);
  head.classList.add("okr-period-head");
  const status = node("p", "gantt-status", message); status.setAttribute("role", "status");
  const content = node("section", "okr-directory");
  view.replaceChildren(link(uiText("← Проекты и Гант"), "#activity", "back-link"), head, status, content);
  const all = objectives.flatMap(row => row.results);
  const initiatives = new Set(all.flatMap(row => row.taskIds));
  const bar = node("div", "okr-directory-bar");
  const totals = node("p", "okr-totals");
  for (const [image, value] of [
    ["target", counted(objectives.length, [uiText("цель"), uiText("цели"), uiText("целей")])],
    ["layers", counted(all.length, [uiText("ключевой результат"), uiText("ключевых результата"), uiText("ключевых результатов")])],
    ["list", counted(initiatives.size, [uiText("инициатива"), uiText("инициативы"), uiText("инициатив")])],
  ]) {
    const stat = node("span", "", value);
    stat.prepend(icon(image, 16));
    totals.append(stat);
  }
  bar.append(totals);
  if (data.progress?.value != null) bar.append(node("span", "okr-period-progress",
    uiText("Готовность плана · ") + aggregateReadiness(data.progress) + (data.progress.hasEstimates ? uiText(" с оценками") : "")));
  content.append(bar);
  const taskRows = new Map(data.items.map(row => [row.id, row]));
  if (!historical) {
    const manage = node("div", "okr-manage");
    const created = (saved, text) => refresh(text, saved.id);
    if (options.directions.length) manage.append(objectiveEditor(ui, plan.id, options.directions, saved => created(saved, uiText("Цель создана.")), plan.title));
    else {
      const empty = node("p", "gantt-context", uiText("Для первой цели нужно направление. "));
      empty.append(link(uiText("Создать направление"), "#new/direction", "text-link"));
      manage.append(empty);
    }
    if (objectives.length) manage.append(resultEditor(ui, objectives, options.tasks, saved => created(saved, uiText("Ключевой результат создан.")), plan.title));
    for (const button of manage.querySelectorAll(".okr-editor")) button.prepend(icon("plus", 16));
    const attach = ui.button(uiText("Привязать задачу к плану"), "button button-secondary okr-attach", () =>
      addPlanTask(ui, plan, attach, () => refresh(uiText("Состав плана перечитан.")), options.tasks));
    manage.append(attach);
    bar.append(manage);
  }
  const needsReview = data.gaps.unavailableReadinessTaskIds || [];
  if (needsReview.length) content.append(renderNeedsReview(ui, {needsReview, taskRows, all, plan, planURL}));
  if (historical) content.append(node("p", "cycle-stamp", archiveStamp(plan)?.text || uiText("Снимок на момент закрытия") + (plan.closedAt ? " · " + timestampDateText(plan.closedAt) : "")));
  const targetNodes = new Map();
  if (objectives.length) {
    if (!historical && all.length) content.append(node("p", "gantt-context",
      uiText("В столбце «Проверка КР» откройте критерии, чтобы записать замер или ответ «да/нет» с датой и источником.")));
    content.append(renderObjectivesTable(ui, {
      data, plan, historical, options, expanded, remember, refresh, taskRows, targetNodes, planURL,
    }));
  } else content.append(node("p", "empty-state gantt-empty", historical && data.hierarchyRecorded === false ?
    uiText("В снимке этого цикла цели и результаты не были зафиксированы.") : uiText("В этом плане пока нет целей.")));
  if (data.gaps.unlinkedTaskIds.length && data.hierarchyRecorded !== false) {
    content.append(renderUnlinkedTasks(ui, {data, plan, planURL, refresh}));
  }
  if (!historical) {
    mountOkrBoardSuggestions(ui, content, {planId: plan.id, onApplied: () => refresh(uiText("Связь с КР обновлена."))});
  }
  targetNodes.get(focusId)?.focus({preventScroll: true});
}

export async function boardPage(ui, view, planId, planURL, catalogTitle) {
  const {api} = ui;
  const board = await api("plan/okr-board?id=" + encodeURIComponent(planId));
  if (!view.isConnected) return;
  let options = board.historical ? {plans: (await api("plans")).items} : await api("plan/okr-options");
  if (!view.isConnected) return;
  const state = history.state?.okrBoard;
  const expanded = new Set(state?.planId === planId ? state.expanded : []);
  const remember = () => {
    history.replaceState({...history.state, okrBoard: {planId, expanded: [...expanded]}}, "");
  };
  let refreshVersion = 0;
  const ctx = {
    ui, view, catalogTitle, expanded, remember, planURL,
    getOptions: () => options,
    refresh: async (message, focusId) => {
      const version = ++refreshVersion;
      const [fresh, choices] = await Promise.all([api("plan/okr-board?id=" + encodeURIComponent(planId)), api("plan/okr-options")]);
      if (version !== refreshVersion || !view.isConnected) return;
      options = choices;
      drawBoard(ctx, fresh, message, focusId);
    },
  };
  drawBoard(ctx, board);
}
