import {uiText} from "./workspace-language.js";
import {planScopeButton, planScopeLabel} from "./gantt-scope.js";
import {archiveStamp, timestampDateText} from "./gantt-cycle.js";
import {dateText} from "./gantt-axis.js";
import {objectiveEditor, resultEditor, rowActions, taskScope, wordingButton} from "./gantt-okr-forms.js";
import {aggregateReadiness, boardURL, resultURL, planName, primaryOf, quantity, threshold, reading, readiness, checkSummary, checkOutcome, contributionPoints, effectiveWeightLabels, weightDescription} from "./gantt-okr-values.js";
import {cardPage, initiativesPanel} from "./gantt-okr-detail.js";
import {mountOkrBoardSuggestions} from "./offplan-gantt.js";
import {activityCatalog} from "./project-activity.js";

const catalogTitle = uiText("Цели и ключевые результаты");
export function okrLink(ui, planId) {
  return ui.link(planId ? catalogTitle : uiText("Проекты и Гант"), planId ? boardURL(planId) : "#activity", "text-link");
}

async function boardPage(ui, view, planId, planURL) {
  const {api, node, link, labelled, option, pageHead, counted} = ui;
  const board = await api("plan/okr-board?id=" + encodeURIComponent(planId));
  if (!view.isConnected) return;
  let options = board.historical ? {plans: (await api("plans")).items} : await api("plan/okr-options");
  if (!view.isConnected) return;
  const state = history.state?.okrBoard;
  const expanded = new Set(state?.planId === planId ? state.expanded : []);
  function remember() {
    history.replaceState({...history.state, okrBoard:{planId, expanded:[...expanded]}}, "");
  }
  async function refresh(message, focusId) {
    const [fresh, choices] = await Promise.all([api("plan/okr-board?id=" + encodeURIComponent(planId)), api("plan/okr-options")]);
    options = choices;
    draw(fresh, message, focusId);
  }
  function draw(data, message = "", focusId) {
    if (!view.isConnected) return;
    const {plan, objectives} = data;
    const historical = data.historical;
    const chooser = node("select");
    for (const entry of options.plans) chooser.append(option(entry.id, planName(entry)));
    chooser.value = plan.id;
    chooser.addEventListener("change", () => ui.go(boardURL(chooser.value)));
    const head = pageHead(catalogTitle, plan.title, labelled(uiText("План или период"), chooser),
      link(uiText("Общий Гант плана"), planURL(plan.id), "button button-secondary"));
    head.classList.add("okr-period-head");
    const status = node("p", "gantt-status", message); status.setAttribute("role", "status");
    const content = node("section", "okr-directory");
    view.replaceChildren(link(uiText("← Проекты и Гант"), "#activity", "back-link"), head, status, content);
    const all = objectives.flatMap(row => row.results);
    const initiatives = new Set(all.flatMap(row => row.taskIds));
    const bar = node("div", "okr-directory-bar");
    const totals = node("p", "okr-totals");
    for (const value of [counted(objectives.length, [uiText("цель"),uiText("цели"),uiText("целей")]),
      counted(all.length, [uiText("ключевой результат"),uiText("ключевых результата"),uiText("ключевых результатов")]),
      counted(initiatives.size, [uiText("инициатива"),uiText("инициативы"),uiText("инициатив")])]) totals.append(node("span", "", value));
    bar.append(totals);
    if (data.progress?.value != null) bar.append(node("span","okr-period-progress",
      uiText("Готовность инициатив · ") + aggregateReadiness(data.progress) + (data.progress.hasEstimates ? uiText(" с оценками") : "")));
    content.append(bar);
    const taskRows = new Map(data.items.map(row => [row.id, row]));
    const needsReview = data.gaps.unavailableReadinessTaskIds || [];
    if (needsReview.length) {
      const review = node("details", "okr-extra-work okr-readiness-review");
      review.append(node("summary", "text-link", uiText("Сверить источники готовности · ") +
        counted(needsReview.length, [uiText("работа"),uiText("работы"),uiText("работ")])));
      const list = node("ul", "okr-work-list");
      for (const id of needsReview) {
        const task = taskRows.get(id);
        const item = node("li");
        item.append(link(task.title, planURL(plan.id,id), "text-link"));
        const source = task.readiness.source;
        item.append(node("small", "okr-sub", uiText("Источник недоступен · ") + source.path + uiText(" · строка ") + source.line));
        const results = all.filter(result => result.taskIds.includes(id));
        for (const result of results) {
          const contribution = task.exclusion || result.exclusion ? uiText("Исключено из расчёта") :
            result.progress?.contributions?.[id] == null ? uiText("Вклад пока не рассчитан") :
            uiText("Вклад ") + contributionPoints(result.progress,id);
          const edge = node("small", "okr-sub", contribution + " · ");
          edge.append(link(result.title, resultURL(result.id,plan.id,"initiatives"), "text-link"));
          item.append(edge);
        }
        if (!results.length) item.append(node("small", "okr-sub", uiText("Работа вне расчёта КР")));
        list.append(item);
      }
      review.append(list);
      content.append(review);
    }
    if (historical) content.append(node("p", "cycle-stamp", archiveStamp(plan)?.text || uiText("Снимок на момент закрытия") + (plan.closedAt ? " · " + timestampDateText(plan.closedAt) : "")));
    function created(saved, text) { return refresh(text, saved.id); }
    function editActions(row, kind) {
      const isGoal = kind === "objective";
      return rowActions(ui, (isGoal ? uiText("Действия с целью «") : uiText("Действия с КР «")) + row.title + uiText("»"),
        wordingButton(ui, row, kind, () => refresh(uiText("Формулировка сохранена."), row.id)),
        planScopeButton(ui, {plan, kind, id:row.id, title:row.title, exclusion:row.exclusion,
          refresh:message => refresh(message, row.id)}));
    }
    const targetNodes = new Map();
    if (objectives.length) {
      if (!historical && all.length) content.append(node("p", "gantt-context",
        uiText("В столбце «Проверка КР» откройте критерии, чтобы записать замер или ответ «да/нет» с датой и источником.")));
      const table = node("table", "okr-table");
      const caption = node("caption", "okr-sr", uiText("Цели периода, ключевые результаты, факты, условия и готовность инициатив"));
      const labels = [uiText("Цель"), uiText("Ключевой результат"), uiText("Проверка КР"), uiText("Порог"), uiText("Инициативы")];
      const header = table.createTHead().insertRow();
      for (const label of labels) { const cell = node("th","",label); cell.scope = "col"; header.append(cell); }
      table.prepend(caption);
      const goalWeights = effectiveWeightLabels(data.progress);
      for (const objective of objectives) {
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
        if (objective.progress?.value != null) goalSummary.append(node("small", "okr-sub", uiText("Готовность ") + aggregateReadiness(objective.progress)));
        if (objective.exclusion) {
          goal.classList.add("okr-excluded");
          goalSummary.append(node("small", "okr-scope-note", planScopeLabel(objective.exclusion)));
        }
        if (!historical) goalSummary.append(editActions(objective, "objective"));
        for (const [index, result] of (objective.results.length ? objective.results : [null]).entries()) {
          const row = body.insertRow();
          if (!index) row.append(goal);
          if (!result) { const empty = node("td", "okr-empty-cell", uiText("Ключевых результатов пока нет.")); empty.colSpan=4; row.append(empty); continue; }
          const name = node("th","okr-kr"); name.scope="row";
          const a = link(result.title, resultURL(result.id, plan.id), "text-link");
          name.append(a); targetNodes.set(result.id, a); row.append(name);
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
          if (!historical) name.append(editActions(result, "key_result"));
          function cell(index, value) {
            const td = node("td", "", value); td.dataset.label = labels[index]; row.append(td); return td;
          }
          const current = cell(2, "");
          const primary = primaryOf(result);
          const latest = primary?.measurement || result.measurement;
          const empty = historical ? uiText("В снимке нет данных о проверке")
            : result.unit ? uiText("Замер ещё не внесён") : uiText("Критерии не заданы");
          const summary = checkSummary(result) || (latest ? uiText("Подробнее о замере") : empty);
          const criteriaLink = link(summary, resultURL(result.id, plan.id, "criteria"), "text-link");
          criteriaLink.setAttribute("aria-label", summary + uiText(". Критерии и измерения · ") + result.title);
          current.append(criteriaLink);
          const outcome = checkOutcome(result);
          if (outcome) current.append(node("small", "okr-sub", outcome));
          if (latest) current.append(node("small", "okr-sub", uiText("Замер · ") + reading(result) + " · " + dateText(latest.date)));
          else if (primary?.baseline) current.append(node("small", "okr-sub",
            uiText("Исходно · ") + quantity(primary.baseline.value, primary.unit) + " · " + dateText(primary.baseline.date)));
          cell(3, threshold(result));
          const work = cell(4, "");
          const count = counted(result.taskIds.length, [uiText("инициатива"),uiText("инициативы"),uiText("инициатив")]);
          const toggle = ui.button(count, "okr-expand", () => {
            if (expanded.has(result.id)) expanded.delete(result.id);
            else expanded.add(result.id);
            remember(); showPanel();
          });
          const panelId = "okr-initiatives-" + encodeURIComponent(result.id);
          toggle.setAttribute("aria-controls", panelId);
          work.append(toggle);
          if (result.progress?.value != null) {
            const meter = node("span", "okr-readiness-meter");
            const fill = node("span"); fill.style.width = Number(result.progress.value) + "%";
            meter.append(fill); meter.setAttribute("aria-hidden", "true");
            work.append(meter, node("small", "okr-sub", readiness(result.progress) + (result.progress.hasEstimates ? uiText(" с оценками") : "")));
          }
          let detail;
          function showPanel() {
            const open = expanded.has(result.id);
            toggle.setAttribute("aria-expanded", String(open));
            toggle.setAttribute("aria-label", (open ? uiText("Свернуть") : uiText("Раскрыть")) + uiText(" инициативы · ") + result.title);
            if (open && !detail) {
              detail = node("tr", "okr-expanded-row");
              const td = node("td"); td.colSpan = 4;
              const rows = result.taskIds.map(id => taskRows.get(id) || {id, missing:true});
              const panel = initiativesPanel(ui, {...result, root:data.root}, rows, plan, historical, options, planURL,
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
      }
      content.append(table);
    } else content.append(node("p", "gantt-empty", historical && data.hierarchyRecorded === false ?
      uiText("В снимке этого цикла цели и результаты не были зафиксированы.") : uiText("В этом плане пока нет целей.")));
    if (!historical) {
      const manage = node("div", "okr-manage");
      if (options.directions.length) manage.append(objectiveEditor(ui, plan.id, options.directions, saved => created(saved, uiText("Цель создана."))));
      else {
        const empty = node("p","gantt-context",uiText("Для первой цели нужно направление. "));
        empty.append(link(uiText("Создать направление"), "#new/direction","text-link"));
        manage.append(empty);
      }
      if (objectives.length) manage.append(resultEditor(ui, objectives, options.tasks, saved => created(saved, uiText("Ключевой результат создан."))));
      content.append(manage);
    }
    if (data.gaps.unlinkedTaskIds.length && data.hierarchyRecorded !== false) {
      const box = node("details", "okr-extra-work");
      const rows = new Map(data.items.map(row => [row.id,row]));
      box.append(node("summary", "text-link", uiText("Работы периода без связи с КР · ") + data.gaps.unlinkedTaskIds.length));
      const list = node("ul", "okr-work-list");
      for (const id of data.gaps.unlinkedTaskIds) {
        const row = rows.get(id); const li = node("li");
        if (row && !row.missing) li.append(link(row.title,planURL(plan.id,id),"text-link"), node("small","okr-sub", taskScope(row)));
        else li.textContent = uiText("Карточка задачи недоступна · ") + id;
        list.append(li);
      }
      box.append(list); content.append(box);
    }
    if (!historical) {
      mountOkrBoardSuggestions(ui, content, {planId: plan.id, onApplied: () => refresh(uiText("Связь с КР обновлена."))});
    }
    targetNodes.get(focusId)?.focus({preventScroll:true});
  }
  draw(board);
}

export async function openOKR(ui, view, id, planURL, planId = new URLSearchParams(location.hash.split("?")[1]).get("plan")) {
  if (id) return cardPage(ui, view, id, planId, planURL);
  if (planId) return boardPage(ui, view, planId, planURL);
  return activityCatalog(ui, view);
}
