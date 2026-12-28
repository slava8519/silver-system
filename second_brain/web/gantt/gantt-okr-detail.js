import {uiText} from "../shared/i18n.js";
import {isDraftShowMode, membershipButton, planScopeButton, planScopeLabel, readDraftParam, withDraftParam} from "./gantt-scope.js";
import {archiveStamp, timestampDateText} from "./gantt-cycle.js";
import {cardLinks, mountTargetContextSkills} from "./gantt-detail.js";
import {assignmentEditor, initiativeButton, linkEditor, openKrForm, openWeightModal, rowActions, taskScope, wordingButton} from "./gantt-okr-forms.js";
import {acceptedOn, boardURL, checkOutcome, checkSummary, childrenReadiness, contributionPoints, effectiveWeightLabels, fractionPercent, observationDateText, planName, primaryOf, quantity, reading, readiness, readinessLabel, symbols, threshold, weightDescription} from "./gantt-okr-values.js";
import {criterionRowActions} from "./gantt-okr-criterion-actions.js";
import {criterionEditor, evidence, krKindClass, krTypeBadge, observationEditor, readinessEditor, relationsEditor, resolveKrKind, thresholdEditor, weightEditor} from "./gantt-okr-tracking.js";
export {krKindClass, krTypeBadge, resolveKrKind};

function section(ui, title) {
  const panel = ui.node("section", "okr-detail-section");
  const h = ui.node("h2", "work-heading", title); h.tabIndex = -1;
  panel.append(h); return panel;
}
function addControls(ui, where, ...controls) {
  const present = controls.filter(Boolean);
  if (!present.length) return;
  const box = ui.node("div", "okr-manage");
  box.append(...present); where.append(box);
}
function checkReading(ui, entry, criterion, root) {
  const box = ui.node("div", "okr-check-value");
  if (!entry) {
    const status = criterion.status;
    box.append(status === "missing" ? uiText("Нет замера") : status === "incompatible" ? uiText("Несопоставимые данные") :
      status === "unavailable" ? uiText("Источник недоступен") : status === "stale" ? uiText("Данные устарели") : "—");
    return box;
  }
  const value = criterion.kind === "boolean" ? (entry.value ? uiText("Да") : uiText("Нет")) :
    entry.denominator === 0 ? uiText("Нет базы для расчёта") : quantity(entry.value, entry.unit ?? criterion.unit);
  box.append(ui.node("strong", "", value), ui.node("small", "okr-sub", observationDateText(entry.date)));
  if (entry.numerator != null) box.append(ui.node("small", "okr-sub", entry.numerator + " / " + entry.denominator));
  if (entry.displayNote && !entry.source?.unavailable) box.append(ui.node("small", "okr-sub", entry.displayNote));
  if (entry === criterion.measurement && criterion.status === "interim") box.append(ui.node("small", "okr-sub", uiText("Промежуточный замер")));
  if (entry.source) box.append(evidence(ui, root, entry.source));
  return box;
}
function table(ui, labels, cls) {
  const t = ui.node("table", "okr-detail-table " + cls);
  const tr = t.createTHead().insertRow();
  for (const label of labels) { const th = ui.node("th", "", label); th.scope = "col"; tr.append(th); }
  return t;
}
function cell(ui, tr, label, ...children) {
  const td = ui.node("td"); td.dataset.label = label; td.append(...children); tr.append(td); return td;
}

function criterionVerdict(criterion) {
  if (criterion.excludedFromCalculation || criterion.resolution?.status === "cancelled") return uiText("Отменено (вне расчёта ОКР)");
  if (criterion.resolution?.status === "accepted_by_stakeholder") {
    return acceptedOn(criterion) ? uiText("Принято заказчиком (100% в ОКР)") : uiText("Требует сверки");
  }
  if (criterion.met === true) return uiText("Выполнен");
  if (criterion.met === false) return uiText("Не выполнен");
  if (criterion.status === "interim") return uiText("Промежуточный замер");
  if (criterion.status === "noBase") return uiText("Нет базы для расчёта");
  if (!criterion.measurement) return uiText("Проверка не записана");
  if (criterion.measurement.source?.unavailable) return uiText("Источник недоступен");
  if (criterion.baseline && criterion.measurement.date < criterion.baseline.date) return uiText("Замер раньше исходной точки");
  if (criterion.kind === "numeric" && criterion.target == null) return uiText("Порог не задан");
  return uiText("Требует сверки");
}

function criteriaPanel(ui, card, historical, done, plan = null, draftShowMode = false) {
  const {node} = ui;
  const box = section(ui, uiText("Критерии и измерения"));
  const criteria = card.criteria || [];
  if (criteria.length) {
    const t = table(ui, [uiText("Критерий"),uiText("Исходная точка"),uiText("Условие"),uiText("Последняя проверка"),uiText("Итог")], "okr-criteria-table");
    const body = t.createTBody();
    for (const c of criteria) {
      const tr = body.insertRow();
      const name = node("th","",c.title); name.scope = "row";
      if (c.shortLabel && c.shortLabel !== c.title) name.append(node("small", "okr-sub", uiText("Подпись") + ": " + c.shortLabel));
      if (c.primary) name.append(node("small", "okr-sub",uiText("Основная метрика")));
      if (c.weight != null) name.append(node("small", "okr-sub", uiText("Вес") + " · " + fractionPercent(c.weight)));
      if (c.proportional) name.append(node("small", "metric-proportional", uiText("Пропорционально")));
      if (c.window) name.append(node("small", "okr-sub", c.window));
      if (c.period === "month") name.append(node("small", "okr-sub",
        c.mode === "every" ? uiText("Поддерживать каждый месяц") : uiText("Достичь за один месяц")));
      if (c.period === "test") name.append(node("small", "okr-sub", uiText("По итогам теста")));
      if (c.period === "check") name.append(node("small", "okr-sub", uiText("По итогам проверки")));
      if (c.monthlyTargets && Object.keys(c.monthlyTargets).length) {
        name.append(node("small", "okr-sub", Object.entries(c.monthlyTargets).map(([m, v]) => m + ": " + v).join(" · ")));
      }
      const critActions = !historical ? criterionRowActions(ui, {plan, result: card, criterion: c, done, historical, draftShowMode}) : null;
      if (critActions) name.append(critActions);
      tr.append(name);
      cell(ui,tr,uiText("Исходная точка"),checkReading(ui,c.baseline,{...c,status:null},card.root));
      const thresholdCell = cell(ui,tr,uiText("Условие"),c.kind === "boolean" ? uiText("Да") : c.target == null ? "—" : symbols[c.operator] + " " + quantity(c.target,c.unit));
      const basis = c.targetBasis || c.definition;
      if (basis?.reason) thresholdCell.append(node("small", "okr-sub", basis.reason));
      if (basis?.source) thresholdCell.append(evidence(ui, card.root, basis.source));
      if (draftShowMode) {
        cell(ui, tr, uiText("Последняя проверка"), node("span", "okr-sub", uiText("Запланировано")));
        cell(ui, tr, uiText("Итог"), node("span", "okr-sub", uiText("Запланировано")));
      } else {
        cell(ui,tr,uiText("Последняя проверка"),checkReading(ui,c.measurement,c,card.root));
        const needsReview = c.resolution?.status === "accepted_by_stakeholder" && !acceptedOn(c);
        const verdict = cell(ui,tr,uiText("Итог"),node("span", needsReview ? "okr-sub" : c.met === true ? "okr-met" : c.met === false ? "okr-unmet" : "okr-sub",
          criterionVerdict(c)));
        if (c.confirmedWindow) verdict.append(node("small", "okr-sub", c.confirmedWindow));
        const decision = c.resolution;
        if (decision?.date) verdict.append(node("small", "okr-sub", observationDateText(decision.date)));
        if (decision?.reason) verdict.append(node("small", "okr-sub", decision.reason));
        if (decision?.source) verdict.append(evidence(ui, card.root, decision.source));
      }
    }
    box.append(t);
  } else if (!card.unit) box.append(node("p","gantt-context",historical ? uiText("В снимке нет критериев.") : uiText("Критерии пока не заданы.")));
  if (card.unit && !primaryOf(card)) {
    const legacy = node("div","okr-direct-metric");
    legacy.append(node("strong","",uiText("Метрика КР · ") + card.unit),
      draftShowMode ? node("span", "okr-sub", uiText("Запланировано")) : checkReading(ui,card.measurement,{unit:card.unit},card.root));
    box.append(legacy);
  }
  if (!historical) {
    addControls(ui,box,!draftShowMode && observationEditor(ui,card,done),criterionEditor(ui,card,done),thresholdEditor(ui,card,done));
    const history = node("details","okr-audit");
    const records = [];
    function past(name, rows, c, label) {
      const end = rows === c.history && !c.measurement ? undefined : -1;
      for (const r of (rows || []).slice(0, end).reverse()) {
        const li = node("li"); li.append(node("span","", name + " · " + label),checkReading(ui,r,c,card.root)); records.push(li);
      }
    }
    if (!primaryOf(card)) past(card.title,card.history,{unit:card.unit},uiText("замер"));
    for (const c of criteria) {
      past(c.title,c.history,c,uiText("проверка")); past(c.title,c.baselineHistory,c,uiText("исходная точка"));
      for (const change of (c.targetHistory || []).slice().reverse()) {
        const li = node("li","", c.title + " · " + timestampDateText(change.changedAt) + " · " +
          (symbols[change.fromOperator] ? symbols[change.fromOperator] + " " : "") + (change.fromTarget == null ? "—" : quantity(change.fromTarget,change.fromUnit ?? c.unit)) + " → " + symbols[change.operator] + " " + quantity(change.target,change.unit ?? c.unit));
        if (change.reason) li.append(node("small", "okr-sub", change.reason));
        if (change.source) li.append(evidence(ui, card.root, change.source));
        records.push(li);
      }
    }
    if (records.length) {
      const list = node("ul"); list.append(...records);
      history.append(node("summary","text-link",uiText("История измерений и порогов")),list); box.append(history);
    }
  }
  return box;
}

export function initiativesPanel(ui, card, rows, plan, historical, options, planURL, done, inline = false, draftShowMode = false, draftParam = null) {
  const {node, link} = ui;
  const box = section(ui,uiText("Инициативы"));
  if (inline) box.classList.add("okr-inline-panel");
  if (!historical) {
    const tools = node("div", "okr-initiative-tools");
    tools.append(initiativeButton(ui, card, options.projects || [], () => done(uiText("Инициатива добавлена."), "initiatives")));
    box.append(tools);
  }
  if (card.progress && !draftShowMode) {
    const coverage = node("p","okr-coverage");
    const parts = [];
    const included = card.exclusion ? 0 : rows.filter(row => !row.exclusion).length;
    if (card.exclusion) parts.push(card.progress.retained
      ? uiText("Все инициативы вне расчёта. Показана сохранённая готовность КР.")
      : uiText("КР вне расчёта периода. Веса инициатив относятся к собственной готовности КР."));
    else if (included < rows.length) parts.push(uiText("В расчёте ") + included + uiText(" из ") + rows.length);
    if (card.progress.weightSum != null && included > 0) {
      const label = included < rows.length ? uiText("Исходный вес включённых инициатив") : uiText("Распределено веса");
      parts.push(label + " · " + fractionPercent(card.progress.weightSum));
    }
    if (card.progress.missingWeights.length) parts.push(uiText("Без веса: ") + card.progress.missingWeights.length);
    if (card.progress.missingValues.length) parts.push(uiText("Без готовности: ") + card.progress.missingValues.length);
    coverage.textContent = parts.join(" · "); box.append(coverage);
  }
  if (rows.length) {
    const weights = effectiveWeightLabels(card.progress);
    const column = card.progress?.childFormula ? uiText("Вклад в готовность работ") : uiText("Вклад в КР");
    const t = table(ui,[uiText("Инициатива"),uiText("Вес в КР"),uiText("Готовность"),column], "okr-initiative-table");
    const body = t.createTBody();
    for (const row of rows) {
      const r = body.insertRow();
      const th = node("th"); th.scope = "row";
      if (row.missing) th.textContent = uiText("Карточка недоступна · ") + row.id;
      else if (plan) th.append(link(row.title, withDraftParam(planURL(plan.id, row.id), draftParam), "text-link"));
      else th.append(cardLinks(ui,card.root)(row.title,row.path));
      const exclusion = row.exclusion || card.exclusion;
      if (exclusion) {
        th.classList.add("okr-excluded");
        th.append(node("small", "okr-scope-note", planScopeLabel(exclusion)));
      }
      const scope = taskScope(row); if (scope) th.append(node("small","okr-sub",scope));
      if (!historical && !row.missing && row.revision) {
        const rename = wordingButton(ui, row, "task", () => done(uiText("Формулировка инициативы сохранена."), "initiatives"), card.id);
        const scopeAction = planScopeButton(ui, {plan, kind:"task", id:row.id, title:row.title, exclusion,
          refresh:message => done(message, "initiatives")});
        th.append(rowActions(ui, uiText("Действия с инициативой «") + row.title + uiText("»"), rename, scopeAction,
          membershipButton(ui, plan, row, message => done(message, "initiatives"))));
      }
      if (row.plans?.length) {
        const plans = node("details","okr-other-plans"); plans.append(node("summary","text-link",uiText("В планах")));
        for (const p of row.plans) plans.append(link(planName(p), withDraftParam(planURL(p.id, row.id), draftParam), "text-link"));
        th.append(plans);
      }
      r.append(th);
      const weight = weightDescription(weights, card.progress, row.id, card.taskWeights?.[row.id]);
      const weightCell = cell(ui,r,uiText("Вес в КР"),weight.text);
      for (const note of [weight.baseNote, weight.precisionNote]) {
        if (note) weightCell.append(node("small","okr-sub",note));
      }
      if (draftShowMode) {
        cell(ui, r, uiText("Готовность"), uiText("Запланировано"));
        cell(ui, r, column, "—");
      } else {
        const state = row.readiness;
        const actual = cell(ui,r,uiText("Готовность"),readiness(state));
        if (state) {
          actual.append(node("small","okr-sub",(state.kind === "estimate" ? uiText("Оценка") : uiText("Факт")) + " · " + observationDateText(state.date)));
          if (state.reason) {
            const note = node("details","okr-proof"); note.append(node("summary","text-link",uiText("Основание")),node("p","",state.reason));
            actual.append(note);
          }
          if (state.source) actual.append(evidence(ui,card.root,state.source));
        }
        cell(ui,r,column,contributionPoints(card.progress,row.id));
      }
    }
    box.append(t);
  } else box.append(node("p","gantt-context",uiText("Связанных инициатив пока нет.")));
  if (!historical) {
    const tasks = options.tasks || [];
    const linkTask = linkEditor(ui,card,tasks,() => done(uiText("Инициатива привязана."),"initiatives"));
    const allocBtn = rows.some(r => !r.missing) ? ui.button(uiText("Веса инициатив"), "button button-secondary", e => openWeightModal(ui, {
      scope: "key_result", ownerId: card.id, title: card.title, revision: card.revision, trigger: e.currentTarget,
      items: rows.filter(r => !r.missing).map(r => ({id: r.id, title: r.title, weight: card.taskWeights?.[r.id] ?? 0})),
      onSaved: () => done(uiText("Веса инициатив сохранены."), "initiatives"),
    })) : null;
    addControls(ui, box, linkTask, allocBtn, (card.objectiveId || rows.length) && weightEditor(ui,card,rows,done),
      !inline && !draftShowMode && readinessEditor(ui,rows,done,card.id,plan?.id,card.title), !inline && relationsEditor(ui,card,rows,options,done));
  }
  return box;
}

export async function cardPage(ui, view, id, planId, planURL) {
  const {api, node, link, pageHead} = ui;
  let currentPlan = planId, version = 0;
  async function load(message = "", focus) {
    const call = ++version;
    let board, card, options, goalProgress;
    const getBoard = key => api("plan/okr-board?id=" + encodeURIComponent(key));
    const getCard = () => api("plan/okr?id=" + encodeURIComponent(id));
    if (currentPlan) board = await getBoard(currentPlan);
    if (!board?.historical) {
      card = await getCard();
      if (!currentPlan && card.planId) { currentPlan = card.planId; board = await getBoard(currentPlan); }
    }
    if (board) {
      const parent = board.objectives.find(g => g.results.some(r => r.id === id));
      if (!parent) {
        if (view.isConnected && call === version) view.replaceChildren(link(uiText("← Цели периода"),boardURL(currentPlan),"back-link"),
          ui.notice(uiText("В выбранном плане нет этого ключевого результата.")));
        return;
      }
      const periodResult = parent.results.find(r => r.id === id);
      goalProgress = parent.progress;
      card = {...periodResult, ...(!board.historical && card), root:board.root, directionTitle:parent.directionTitle, objective:parent.title,
        progress:periodResult.progress, weight:periodResult.weight, taskWeights:periodResult.taskWeights, taskIds:periodResult.taskIds};
    }
    const historical = Boolean(board?.historical);
    const draftParam = readDraftParam(location.hash);
    const draftShowMode = !historical && isDraftShowMode(board ? {...board, plan: board.plan} : card, location.hash);
    let planView;
    if (!historical) {
      [options, planView] = await Promise.all([
        api("plan/okr-options"),
        board && !board.metricBindings ? api("plan?id=" + encodeURIComponent(currentPlan)).catch(() => null) : null,
      ]);
    }
    if (!view.isConnected || call !== version) return;
    card.taskIds ||= card.tasks.map(row => row.id);
    const physical = new Map((board?.items || options.tasks || []).map(row => [row.id,row]));
    const details = new Map((card.tasks || []).map(row => [row.id,row]));
    const rows = card.taskIds.map(key => ({id:key,...details.get(key),...physical.get(key)}));
    const plan = board && {
      ...board.plan,
      objectives: board.objectives,
      items: board.items,
      metricBindings: board.metricBindings ?? planView?.metricBindings,
      ...(planView?.metrics ? {metrics: planView.metrics} : {}),
    };
    const nav = node("nav","okr-detail-nav work-tools");
    nav.append(link(plan ? "← " + plan.title : uiText("← Проекты и Гант"), withDraftParam(boardURL(currentPlan), draftParam), "back-link"));
    if (plan) nav.append(link(uiText("Ветвь КР в Ганте"), withDraftParam(planURL(plan.id) + "?" + new URLSearchParams({okr:id}), draftParam), "text-link"));
    const actions = [];
    if (!historical) {
      actions.push(ui.button(uiText("Редактировать"), "button button-secondary", e => openKrForm(ui, {
        plan, objectives: plan?.objectives || [], tasks: options.tasks || [], projects: options.projects || [],
        result: card, trigger: e.currentTarget, done: () => load(uiText("Ключевой результат обновлён.")),
      })));
      actions.push(wordingButton(ui, card, "key_result", () => load(uiText("Формулировка КР сохранена."))));
      const scopeAction = planScopeButton(ui, {plan, kind:"key_result", id, title:card.title, exclusion:card.exclusion, refresh:load});
      if (scopeAction) actions.push(scopeAction);
    }
    if (!historical) actions.push(cardLinks(ui,card.root)(uiText("Карточка в Obsidian ↗"),card.path));
    const header = pageHead(uiText("Цель · ") + card.objective,card.title,...actions);header.classList.add("okr-period-head");
    const status = node("p","gantt-status",message);status.setAttribute("role","status");
    const overview = node("dl","okr-overview");
    function metric(label, value, small) {
      const part = node("div");part.append(node("dt","",label),node("dd","",value));
      if (small) part.append(node("small","okr-sub",small)); overview.append(part);
    }
    const last = primaryOf(card)?.measurement || card.measurement;
    const deadline = card.outcome?.mode === "deadline";
    if (!draftShowMode && !deadline && (card.unit || primaryOf(card))) {
      metric(uiText("Последний замер"), reading(card), last ? observationDateText(last.date) : uiText("Замер ещё не внесён"));
      metric(primaryOf(card) ? uiText("Порог") : uiText("Ориентир"),threshold(card),
        !primaryOf(card) && card.target != null ? uiText("Условие сравнения не задано") : "");
    }
    if (!draftShowMode && !deadline && card.criteria?.length) metric(uiText("Проверка критериев"),checkSummary(card),checkOutcome(card));
    if (draftShowMode) {
      metric(uiText("Готовность результата"), uiText("Драфт · без текущих %"), uiText("Запланировано"));
      if (rows.length) metric(uiText("Готовность инициатив"), uiText("Запланировано"));
    } else {
      if (card.progress?.readinessBasis) {
        const state = card.progress.awaitingAcceptance ? uiText("Ожидает приёмки") : readinessLabel(card.progress.readinessBasis);
        metric(uiText("Готовность результата"), (card.progress.hasEstimates ? "≈" : "") + readiness(card.progress), state);
      }
      const work = childrenReadiness(card.progress);
      if (work) metric(uiText("Готовность инициатив"),readiness(work),work.value != null ?
        (work.hasEstimates ? uiText("С учётом оценок") : uiText("По фактической готовности")) : uiText("Для расчёта нужны веса и готовность"));
    }
    if (card.objectiveId) {
      const weight = weightDescription(effectiveWeightLabels(goalProgress), goalProgress, card.id, card.weight);
      const note = [weight.baseNote, weight.precisionNote];
      if (goalProgress && !draftShowMode) {
        const label = goalProgress.childFormula ? uiText("Вклад в общую готовность КР · ") : uiText("Вклад в готовность цели · ");
        note.push(label + contributionPoints(goalProgress,card.id));
      }
      metric(uiText("Вес КР в цели"), weight.text, note.filter(Boolean).join(" · "));
    }
    const criteria = criteriaPanel(ui, card, historical, load, plan, draftShowMode);
    const initiatives = initiativesPanel(ui, card, rows, plan, historical, options, planURL, load, false, draftShowMode, draftParam);
    view.replaceChildren(nav,header,status);
    if (card.exclusion) {
      header.classList.add("okr-excluded-head");
      view.append(node("p","okr-scope-note",planScopeLabel(card.exclusion)));
    }
    if (historical) view.append(node("p","cycle-stamp",archiveStamp(plan)?.text || uiText("Снимок на момент закрытия · ") + timestampDateText(plan.closedAt)));
    if (overview.children.length) view.append(overview);
    view.append(criteria,initiatives);
    if (card.contextProjects?.length) {
      const context = section(ui,uiText("Контекстные проекты"));
      const list = node("ul","okr-work-list");
      for (const project of card.contextProjects) {
        const item = node("li");
        if (project.missing) item.textContent = uiText("Карточка проекта недоступна · ") + project.id;
        else item.append(link(project.title,"#record/" + encodeURIComponent(project.id),"text-link"));
        list.append(item);
      }
      context.append(list); view.append(context);
    }
    if (!historical && !card.objectiveId) view.append(assignmentEditor(ui,card,options));
    const skillsHost = node("div");
    view.append(skillsHost);
    await mountTargetContextSkills(skillsHost, {
      api,
      target: {kind: "key_result", id: card.id || id},
      targetTitle: card.title || id,
      directionId: card.direction || "",
      directionTitle: card.directionTitle || "",
      root: card.root || "",
      getPageVersion: () => version,
      pageVersion: call,
    });
    if (focus) (focus === "criteria" ? criteria : initiatives).querySelector("h2").focus();
  }
  const requestedSection = new URLSearchParams(location.hash.split("?")[1]).get("section");
  await load("", ["criteria", "initiatives"].includes(requestedSection) ? requestedSection : undefined);
}
