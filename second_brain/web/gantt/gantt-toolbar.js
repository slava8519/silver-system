import {english, uiText} from "../shared/i18n.js";
import {dayOf, futureReportStart, planQuarter, zoomPeriod} from "./gantt-axis.js";
import {openCarryoverModal} from "./gantt-okr-forms.js";
import {iconSvg, modeSwitch} from "./gantt-layers.js";
import {newWorkForm} from "./gantt-dependencies.js";
import {archiveStamp, closedDay, closedStamp, cyclePreview} from "./gantt-cycle.js";
import {planProjects} from "./project-participation.js";
import {createLayerController, readInspectorDock, writeInspectorDock} from "./gantt-chart-setup.js";

export {createLayerController, readInspectorDock, writeInspectorDock};

export function resolvePlanClock(plan, projectView, todayDayFn) {
  const closed = !projectView && plan.status === "closed";
  const archive = closed ? archiveStamp(plan) : null;
  const today = archive?.date ? dayOf(archive.date) : closed ? closedDay(plan.closedAt) : todayDayFn();
  const hasStatusDay = !closed || !!archive?.date || (!archive && !!plan.closedAt);
  const cursorLabel = archive?.label || (closed ? uiText("Закрытие") : uiText("Сегодня"));
  return {closed, archive, today, hasStatusDay, cursorLabel};
}

export function createPlanChooser(ui, {items, value, ariaLabel, isDialogOpen, onSelect}) {
  const {node, option} = ui;
  const chooser = node("select", "gantt-plan-chooser");
  chooser.setAttribute("aria-label", ariaLabel);
  for (const p of items || []) {
    const label = p.status === "closed"
      ? p.title + uiText(" · закрыт")
      : p.hasOKR ? p.title + " · OKR" : p.title;
    chooser.append(option(p.id, label));
  }
  chooser.append(
    option("__offplan__", uiText("Проекты вне планов")),
    option("__suggestions__", uiText("Предложения: проекты и КР")),
  );
  chooser.value = value;
  chooser.addEventListener("change", () => {
    if (isDialogOpen?.()) { chooser.value = value; return; }
    onSelect(chooser.value);
  });
  return chooser;
}

function quarterTitle(period) {
  const first = new Date(period.start * 86400000);
  const n = Math.floor(first.getUTCMonth() / 3);
  const label = english ? "Q" + (n + 1) : ["I", "II", "III", "IV"][n] + uiText(" квартал");
  return label + " " + first.getUTCFullYear();
}

function kindPrefix(kind, title) {
  const head = ["КР", "KR"].includes(kind) ? /^(?:кр|ключевой результат|kr|key result)(?=$|[\s.·:—–№\d-])/iu : /^(?:цель|objective)(?=$|[\s.·:—–№\d-])/iu;
  return kind && !head.test(title.trim()) ? kind : "";
}

function okrHeading(ctx, {intro, connector, heading, titleLine, headActions, total, presentKpi, context}) {
  const {node, button} = ctx.ui;
  const subtitle = node("div", "gantt-okr-subtitle");
  const tabs = node("div", "gantt-okr-modes");
  const more = button("•••", "gantt-more-tools", () => {
    const open = intro.classList.toggle("gantt-tools-open");
    more.setAttribute("aria-expanded", String(open));
  });
  more.title = uiText("Параметры Ганта");
  more.setAttribute("aria-label", more.title);
  more.setAttribute("aria-expanded", "false");
  titleLine.append(subtitle);
  connector.append(tabs, more, headActions);
  context.prepend(button(uiText("Карточка плана"), "gantt-tool", ctx.openPlan), total, presentKpi);
  return (plan, scope, period, switcher) => {
    tabs.replaceChildren(switcher);
    const quarter = planQuarter(plan);
    heading.textContent = quarter ? quarterTitle(quarter) : plan.title;
    const results = plan.objectives.flatMap(goal => goal.results.filter(kr => !scope || goal.id === scope || kr.id === scope));
    const numbers = results.map(kr => kr.title.match(/^(?:(?:кр|kr)\s*)?(\d+(?:\.\d+)+)(?=\s|$|[·:])/iu)?.[1]);
    const summary = numbers.length && numbers.length <= 5 && numbers.every(Boolean)
      ? uiText("КР") + " " + numbers.join(", ") : uiText("КР") + " · " + results.length;
    subtitle.textContent = scope === "unlinked" ? uiText("Работы без связи с КР") : summary;
    if (period.zoom === "quarter" && period.start !== quarter?.start) subtitle.textContent += " · " + quarterTitle(period);
    heading.title = plan.title;
  };
}

export function createGanttIntro(ctx) {
  const {
    ui, plan, catalog, id, planId, vault, root, projectView, closed, query,
    getPresenting, getSelected, isDialogOpen, onRefresh, onRefreshAfterEdit,
    onRenderProjectFacts, onRenderCycleLinks, presentControls, okrLink, urlFor, chartURL,
  } = ctx;
  const {node, link, button, go} = ui;
  const actions = node("div", "work-tools gantt-plan-actions");
  const chooser = !projectView ? createPlanChooser(ui, {
    items: catalog.items,
    value: planId,
    ariaLabel: uiText("Выбрать план"),
    isDialogOpen,
    onSelect: val => {
      if (val === "__offplan__") go("#offplan-gantt");
      else if (val === "__suggestions__") go("#offplan-gantt?tab=suggestions");
      else go(urlFor(val, null, "", false, getPresenting()));
    },
  }) : null;
  const refreshButton = button(uiText("Обновить"), "button button-secondary", () => {
    if (!isDialogOpen()) onRefresh(uiText("Данные обновлены."));
  });
  actions.append(refreshButton);

  const intro = node("header", "gantt-intro");
  const connector = node("div", "gantt-heading");
  const titleLine = node("div", "gantt-title-line");
  const heading = node("h1", "work-title", plan.title);
  const total = node("span", "gantt-total");
  const presentKpi = node("div", "gantt-present-kpi");
  presentKpi.setAttribute("aria-label", uiText("Сводка плана"));
  if (chooser) {
    const titlePicker = node("div", "gantt-title-picker");
    titlePicker.append(heading, chooser);
    titleLine.append(titlePicker, total, presentKpi);
  } else {
    titleLine.append(heading, total, presentKpi);
  }
  if (presentControls.draftBadge) titleLine.append(presentControls.draftBadge);
  const context = node("div", "gantt-plan-context");
  context.id = "gantt-plan-context";
  context.hidden = query.get("projects") !== "1" || projectView;
  const disclosure = button(projectView ? uiText("О проекте") : uiText("О плане"), "gantt-tool gantt-tool-ghost gantt-context-toggle", () => {
    context.hidden = !context.hidden;
    disclosure.setAttribute("aria-expanded", String(!context.hidden));
  });
  disclosure.setAttribute("aria-controls", context.id);
  disclosure.setAttribute("aria-expanded", String(!context.hidden));
  const headActions = node("div", "gantt-head-actions");
  if (presentControls.draftButton) headActions.append(presentControls.draftButton);
  headActions.append(presentControls.copyLinkButton, presentControls.printButton, presentControls.presentButton, disclosure);
  connector.append(titleLine, headActions);

  const projectFacts = node("p", "gantt-project-facts");
  const projectUpdates = node("details", "gantt-project-updates");
  const navigation = node("div", "work-tools gantt-navigation");
  if (projectView) {
    onRenderProjectFacts(projectFacts, projectUpdates);
    const card = link(uiText("Карточка проекта"), "#record/" + encodeURIComponent(id), "text-link");
    card.classList.add("gantt-related-page");
    headActions.prepend(card);
    navigation.append(link(uiText("← Проекты и Гант"), "#activity", "back-link"));
  } else {
    const goals = okrLink(ui, planId);
    goals.classList.add("gantt-related-page");
    goals.title = goals.textContent;
    goals.textContent = "OKR";
    goals.setAttribute("aria-label", "OKR · " + goals.title);
    headActions.prepend(goals);
    navigation.append(link(uiText("← Все планы"), "#activity?view=plans", "back-link"));
  }
  navigation.append(link(uiText("Показать связи"), "#map?" + new URLSearchParams({id}), "text-link"));
  context.append(node("span", "gantt-vault-name", vault), actions, navigation);
  if (projectView) context.append(projectFacts, projectUpdates);
  if (!projectView) {
    context.append(planProjects(ui, planId, {
      open: query.get("projects") === "1",
      currentPlan: ctx.getPlan,
      refreshChart: () => onRefreshAfterEdit(uiText("Состав плана перечитан.")),
    }));
  }

  const cycleStatus = closed ? node("div", "cycle-heading-status") : null;
  const cycleDate = closed ? node("time", "cycle-stamp") : null;
  if (closed) {
    titleLine.append(cycleDate);
    onRenderCycleLinks(cycleDate, cycleStatus);
    context.append(cycleStatus);
  } else if (!projectView) {
    const close = button(uiText("Закрыть цикл…"), "button button-secondary", () => {
      cyclePreview(ui, ctx.getPlan(), root, close, () => go(chartURL(getSelected())));
    });
    actions.append(close);
  }
  if (!projectView && plan.status !== "draft") {
    const carryBtn = button(uiText("Подготовить следующий квартал"), "button button-secondary", () => {
      const cur = ctx.getPlan?.() || plan;
      openCarryoverModal(ui, {plan: cur, trigger: carryBtn, onDone: saved => go(urlFor(saved.targetPlanId || saved.id, null, "", false, getPresenting()))});
    });
    actions.append(carryBtn);
  }

  intro.append(connector, context);
  const updateHeader = ctx.okrLayout ? okrHeading(ctx, {intro, connector, heading, titleLine, headActions, total, presentKpi, context}) : null;
  return {intro, heading, total, presentKpi, projectFacts, projectUpdates, cycleDate, cycleStatus, updateHeader};
}

function buildScopeSelect(ctx) {
  const {ui, plan, getScope, setScope, getScopeRows, folded, getSelected, isGroupSelection, hasVisibleSelection, isDialogOpen, onUpdateChart, onChoose, onDrawInspector, chartURL} = ctx;
  const {node, option} = ui;
  let scopeRows = plan.items;
  if (!plan.objectives?.length) {
    setScope("");
    return {filter: null, scopeRows};
  }
  const filter = node("select", "gantt-okr-filter");
  filter.setAttribute("aria-label", uiText("Работы по цели или ключевому результату"));
  filter.dataset.control = "scope";
  filter.append(option("", uiText("Все цели и работы")));
  const linked = new Set();
  let included;
  for (const goal of plan.objectives) {
    const group = node("optgroup");
    group.label = goal.title;
    const scopeName = (kind, title) => [kindPrefix(kind, title), title].filter(Boolean).join(" · ");
    group.append(option(goal.id, scopeName(uiText("Цель"), goal.title)));
    const goalTasks = new Set();
    for (const kr of goal.results) {
      group.append(option(kr.id, scopeName(uiText("КР"), kr.title)));
      for (const itemId of kr.taskIds) { linked.add(itemId); goalTasks.add(itemId); }
      if (getScope() === kr.id) included = new Set(kr.taskIds);
    }
    if (getScope() === goal.id) included = goalTasks;
    filter.append(group);
  }
  filter.append(option("unlinked", uiText("Работы без связи с КР")));
  filter.value = getScope();
  if (filter.selectedIndex < 0) { setScope(""); filter.value = ""; }
  filter.title = filter.selectedOptions?.[0]?.textContent || filter.getAttribute("aria-label");
  const activeScope = getScope();
  if (activeScope === "unlinked") scopeRows = plan.items.filter(row => !linked.has(row.id));
  else if (included) scopeRows = plan.items.filter(row => included.has(row.id));
  filter.addEventListener("change", () => {
    if (isDialogOpen()) { filter.value = getScope(); return; }
    onUpdateChart(() => { setScope(filter.value); folded.clear(); }, "scope");
    history.replaceState(history.state, "", chartURL(getSelected(), getScope()));
    const sel = getSelected();
    const currentRows = getScopeRows ? getScopeRows() : scopeRows;
    if (sel && !(isGroupSelection(sel) ? hasVisibleSelection() : currentRows.some(row => row.id === sel))) onChoose(null);
    else if (!sel) onDrawInspector();
  });
  return {filter, scopeRows};
}

function buildTreeDepthToggle(ctx) {
  const {ui, plan, grouping, folded, onUpdateChart} = ctx;
  const {button} = ui;
  if (grouping !== "tree") return null;
  const scope = ctx.getScope();
  const goal = plan.objectives?.find(item => item.id === scope);
  const results = new Set(goal ? goal.results.map(item => item.id) : [scope]);
  const treeKeys = plan.tree.filter(entry => entry.kind === "result" ? !scope || results.has(entry.id)
    : entry.kind === "outside" && !scope).map(entry => entry.key);
  if (!treeKeys.length) return null;
  const collapsed = treeKeys.every(key => folded.has(key));
  const depthLabel = collapsed ? uiText("Раскрыть работы") : uiText("Свернуть до КР");
  const toggle = button("", "gantt-tool gantt-icon-btn gantt-tree-depth", () =>
    onUpdateChart(() => {
      if (collapsed) folded.clear();
      else for (const key of treeKeys) folded.add(key);
    }, "tree-depth"));
  toggle.dataset.control = "tree-depth";
  toggle.setAttribute("aria-label", depthLabel);
  toggle.setAttribute("aria-pressed", String(collapsed));
  toggle.title = depthLabel;
  toggle.append(iconSvg(collapsed
    ? ["M5 6.5L8 3.5l3 3", "M5 9.5L8 12.5l3-3"]
    : ["M5 3.5L8 6.5l3-3", "M5 12.5L8 9.5l3 3"], 15));
  return toggle;
}

export function buildTimeGroup(ctx) {
  const {ui, projectView, fitLabel, period, setPeriod, fit, today, archive, closed, cursorLabel, onUpdateChart} = ctx;
  const {node, button, option} = ui;
  const timeGroup = node("div", "gantt-time-group");
  const zoom = node("select");
  for (const [value, title] of [
    ["fit", fitLabel || (projectView ? uiText("Весь проект") : uiText("Весь план"))],
    ["14", uiText("Две недели")],
    ["42", uiText("Шесть недель")],
    ["quarter", uiText("Квартал")],
    ["year", uiText("Год")],
  ]) zoom.append(option(value, title));
  zoom.dataset.control = "window"; zoom.setAttribute("aria-label", uiText("Окно шкалы"));
  zoom.value = period.zoom || "fit";
  zoom.addEventListener("change", () => onUpdateChart(() => setPeriod(zoomPeriod(zoom.value, period, fit, today)), "window"));
  const travel = (title, label, id, fn) => {
    const b = button(title, "", () => onUpdateChart(fn, id));
    b.setAttribute("aria-label", label);
    b.title = id === "today" ? label + " · T" : label;
    if (id === "today") b.setAttribute("aria-keyshortcuts", "T");
    b.dataset.control = id;
    return b;
  };
  timeGroup.append(zoom,
    travel("‹", uiText("Предыдущее окно"), "prev", () => setPeriod(zoomPeriod("prev", period, fit, today))),
    travel(cursorLabel, archive ? uiText("Показать дату архивной записи") : closed ? uiText("Показать дату закрытия") : uiText("Показать сегодня"), "today", () => setPeriod(zoomPeriod("today", period, fit, today))),
    travel("›", uiText("Следующее окно"), "next", () => setPeriod(zoomPeriod("next", period, fit, today))));
  return timeGroup;
}

export function buildGanttToolbar(ctx) {
  const {
    ui, plan, projectView, closed, mode, setMode, grouping, inspectorDock,
    layerController, isBusy, presenting, isDialogOpen, onUpdateChart, onSetSelected, onRefreshAfterEdit,
  } = ctx;
  const {node, button} = ui;
  const controls = node("div", "gantt-toolbar");
  const mainTools = node("div", "gantt-toolbar-main");
  mainTools.append(modeSwitch(ui, {
    label: projectView ? uiText("Представление проекта") : uiText("Представление плана"),
    selected: mode, report: !projectView,
    onSelect: value => {
      if (value !== "report") return onUpdateChart(() => { setMode(value); }, value);
      if (isBusy() || isDialogOpen()) return;
      const [base, search] = ctx.chartURL(ctx.getSelected(), ctx.getScope()).split("?");
      const params = new URLSearchParams(search);
      params.set("tab", "report");
      const start = closed ? null : futureReportStart(plan, ctx.today);
      if (start && !params.has("asOf")) params.set("asOf", start);
      ui.go(base + "?" + params);
    },
  }));

  const {filter, scopeRows} = buildScopeSelect(ctx);
  if (filter) mainTools.append(filter);
  if (!projectView && plan.objectives?.length && typeof ctx.setKrKind === "function") {
    const kindSel = node("select", "gantt-okr-filter");
    kindSel.dataset.control = "kr-kind";
    kindSel.setAttribute("aria-label", uiText("Тип ключевого результата"));
    for (const [val, label] of [
      ["", uiText("Все типы")], ["monthly_metric", uiText("Ежемесячные метрики")],
      ["quarterly_metric", uiText("Квартальные метрики")], ["deadline", uiText("Проектные КР")],
    ]) kindSel.append(ui.option(val, label));
    kindSel.value = ctx.getKrKind?.() || "";
    kindSel.addEventListener("change", () => {
      if (isDialogOpen()) { kindSel.value = ctx.getKrKind?.() || ""; return; }
      onUpdateChart(() => { ctx.setKrKind(kindSel.value); }, "kr-kind");
      history.replaceState(history.state, "", ctx.chartURL(ctx.getSelected(), ctx.getScope()));
    });
    mainTools.append(kindSel);
  }
  if (!closed && !projectView && plan.metrics?.some(m => ["month","quarter"].includes(m.period))) {
    const metric = node("input", "metric-window");
    metric.type = "month";
    metric.setAttribute("aria-label", uiText("Месяц замера"));
    const [base, search] = ctx.chartURL(ctx.getSelected(), ctx.getScope()).split("?");
    const params = new URLSearchParams(search);
    metric.value = params.get("metricMonth") || plan.metricMonth || params.get("asOf")?.slice(0,7) || "";
    metric.addEventListener("change", () => {
      if (isBusy() || isDialogOpen()) return;
      if (metric.value) params.set("metricMonth", metric.value);
      else params.delete("metricMonth");
      ui.go(base + (params.size ? "?" + params : ""));
    });
    const caption = node("label", "metric-filter", uiText("Замеры"));
    caption.append(metric);
    mainTools.append(caption);
  }
  const depthToggle = buildTreeDepthToggle(ctx);
  if (depthToggle) mainTools.append(depthToggle);

  const add = () => {
    if (isBusy() || isDialogOpen() || presenting) return;
    newWorkForm(ui, plan, addWork, item => {
      if (!projectView) {
        ctx.setScope("");
        ctx.folded.delete("outside");
        ctx.folded.delete("plan/" + plan.id);
      }
      onSetSelected(item.id);
      return onRefreshAfterEdit(projectView ? uiText("Работа добавлена в проект.") : uiText("Веха добавлена в план."));
    });
  };
  const style = "gantt-tool gantt-tool-accent gantt-add-milestone";
  let addWork;
  if (!projectView && plan.revision) {
    addWork = node("select", style + " gantt-create-select");
    const caption = ui.option("", uiText("+ Добавить"));
    caption.disabled = true;
    addWork.append(caption);
    if (plan.objectives?.some(goal => goal.results.length)) addWork.append(ui.option("initiative", uiText("Инициатива")));
    if (plan.objectives?.length) addWork.append(ui.option("key_result", uiText("Ключевой результат")));
    addWork.append(ui.option("task", uiText("Привязать задачу к плану")), ui.option("milestone", uiText("Веха")));
    if (plan.status !== "draft") addWork.append(ui.option("carryover", uiText("Подготовить следующий квартал")));
    addWork.value = "";
    addWork.setAttribute("aria-label", uiText("+ Добавить"));
    addWork.addEventListener("change", () => {
      const type = addWork.value;
      addWork.value = "";
      if (type === "key_result" && !isBusy() && !isDialogOpen() && !presenting) ctx.onAddKeyResult?.(addWork);
      if (type === "initiative") ctx.onAddInitiative(addWork);
      if (type === "task" && !isBusy() && !isDialogOpen() && !presenting) ctx.onAddTask(addWork, saved => {
        ctx.setScope("");
        ctx.folded.delete("plan/" + plan.id);
        ctx.folded.delete("outside");
        onSetSelected(saved.taskId);
        return onRefreshAfterEdit(uiText("Состав плана перечитан."));
      });
      if (type === "milestone") add();
      if (type === "carryover" && !isBusy() && !isDialogOpen() && !presenting) {
        openCarryoverModal(ui, {
          plan,
          trigger: addWork,
          onDone: saved => ui.go(ctx.urlFor ? ctx.urlFor(saved.targetPlanId || saved.id, null, "", false, presenting) : "#gantt?id=" + encodeURIComponent(saved.targetPlanId || saved.id)),
        });
      }
    });
  } else {
    addWork = button(projectView ? uiText("+ Работа") : uiText("+ Веха"), style, add);
    addWork.setAttribute("aria-label", projectView ? uiText("Добавить работу в проект") : uiText("Добавить веху"));
  }
  if (!closed) mainTools.append(addWork);
  else if (!projectView) {
    const carryBtn = button(uiText("Подготовить следующий квартал"), "button button-secondary", () => {
      openCarryoverModal(ui, {
        plan,
        trigger: carryBtn,
        onDone: saved => ui.go(ctx.urlFor ? ctx.urlFor(saved.targetPlanId || saved.id, null, "", false, presenting) : "#gantt?id=" + encodeURIComponent(saved.targetPlanId || saved.id)),
      });
    });
    mainTools.append(carryBtn);
  }

  const endTools = node("div", "gantt-toolbar-end");
  if (mode === "chart") endTools.append(buildTimeGroup(ctx));
  layerController.layerButton.classList.toggle("gantt-display-dock-only", projectView && mode !== "chart");
  layerController.syncPicker({grouping, dock: inspectorDock, mode, customized: layerController.isDisplayCustomized()});
  endTools.append(layerController.layerButton, layerController.layerPanel);
  controls.append(mainTools, endTools);
  controls.addEventListener("scroll", layerController.arrangePicker);
  return {controls, scopeRows};
}

export {closedStamp};
