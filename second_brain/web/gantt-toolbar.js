import {uiText} from "./workspace-language.js";
import {readStorage, writeStorage} from "./shared/storage.js";
import {calendarYear, dayOf} from "./gantt-axis.js";
import {kindPrefix} from "./gantt-tree.js";
import {iconSvg, isDefaultLayers, layerPicker, positionPicker} from "./gantt-layers.js";
import {newWorkForm} from "./gantt-dependencies.js";
import {archiveStamp, closedDay, closedStamp, cyclePreview} from "./gantt-cycle.js";
import {planProjects} from "./project-participation.js";

const INSPECTOR_DOCK_STORAGE_KEY = "second-brain:gantt-inspector-dock";

export function readInspectorDock() {
  return readStorage(INSPECTOR_DOCK_STORAGE_KEY) === "bottom" ? "bottom" : "side";
}

export function writeInspectorDock(dock) {
  writeStorage(INSPECTOR_DOCK_STORAGE_KEY, dock);
}

export function resolvePlanClock(plan, projectView, todayDayFn) {
  const closed = !projectView && plan.status === "closed";
  const archive = closed ? archiveStamp(plan) : null;
  const today = archive?.date ? dayOf(archive.date) : closed ? closedDay(plan.closedAt) : todayDayFn();
  const hasStatusDay = !closed || !!archive?.date || (!archive && !!plan.closedAt);
  const cursorLabel = archive?.label || (closed ? uiText("Закрытие") : uiText("Сегодня"));
  return {closed, archive, today, hasStatusDay, cursorLabel};
}

export function createLayerController(ctx) {
  const {
    ui, view, stage, plan, layers, cursorLabel, projectView, defaultGrouping,
    getMode, getGrouping, setGrouping, getDock, setDock, getSelected,
    isGroupSelection, hasVisibleSelection, isDialogOpen, onUpdateChart, onDeselect,
    onFitTicks, onDrawLinks,
  } = ctx;
  let layerButton, layerPanel, syncPicker;

  const isDisplayCustomized = () => (!projectView && getGrouping() !== defaultGrouping) || (getMode() === "chart" && !isDefaultLayers(layers));

  function applyLayers() {
    for (const item of stage.querySelectorAll("[data-layer]")) {
      item.hidden = !layers.has(item.dataset.layer);
    }
    const legend = stage.querySelector(".gantt-legend");
    if (legend && !legend.querySelector(".gantt-legend-item:not([hidden])")) legend.hidden = true;
    stage.classList.toggle("gantt-show-notes", layers.has("notes"));
    syncPicker({customized: isDisplayCustomized()});
    onFitTicks();
    ctx.onMarkSelection();
  }

  function arrangePicker() {
    const toolbar = layerButton.closest?.(".gantt-toolbar") || layerButton.parentElement;
    if (!toolbar?.isConnected) return;
    if (layerPanel.matches(":popover-open")) {
      const trigger = layerButton.getBoundingClientRect(), bounds = toolbar.getBoundingClientRect();
      if (trigger.right <= bounds.left || trigger.left >= bounds.right) layerPanel.hidePopover();
      else positionPicker(layerButton, layerPanel);
    }
  }

  [layerButton, layerPanel, syncPicker] = layerPicker(ui.node, layers, cursorLabel, projectView, applyLayers, {
    grouping: !projectView ? {
      hasTree: Boolean(plan.tree?.length),
      value: getGrouping(),
      onChange: next => {
        if (isDialogOpen()) { syncPicker({grouping: getGrouping()}); return; }
        onUpdateChart(() => { setGrouping(next); });
        if (isGroupSelection(getSelected()) && !hasVisibleSelection()) onDeselect();
      },
    } : null,
    dock: {
      value: getDock(),
      onChange: next => {
        if (getDock() === next) return;
        setDock(next);
        writeInspectorDock(next);
        stage.style.setProperty("--gantt-title-col", ctx.getTitleColWidth() + "%");
        view.classList.toggle("gantt-layout-side", next === "side");
        syncPicker({dock: next});
        onFitTicks();
        onDrawLinks();
        if (layerPanel.matches(":popover-open")) positionPicker(layerButton, layerPanel);
      },
    },
  });

  return {layerButton, layerPanel, syncPicker, applyLayers, arrangePicker, isDisplayCustomized};
}

export function createGanttIntro(ctx) {
  const {
    ui, plan, catalog, id, planId, vault, root, projectView, closed, query,
    getPresenting, getSelected, isDialogOpen, onRefresh, onRefreshAfterEdit,
    onRenderProjectFacts, onRenderCycleLinks, presentControls, okrLink, urlFor, chartURL,
  } = ctx;
  const {node, link, button, option, go} = ui;
  const actions = node("div", "work-tools gantt-plan-actions");
  let chooser = null;
  if (!projectView) {
    chooser = node("select", "gantt-plan-chooser");
    chooser.setAttribute("aria-label", uiText("Выбрать план"));
    for (const p of catalog.items) chooser.append(option(p.id, p.status === "closed" ? p.title + uiText(" · закрыт") : p.title));
    chooser.append(option("__offplan__", uiText("Проекты вне планов")));
    chooser.value = planId;
    chooser.addEventListener("change", () => {
      if (isDialogOpen()) { chooser.value = planId; return; }
      if (chooser.value === "__offplan__") go("#offplan-gantt");
      else go(urlFor(chooser.value, null, "", false, getPresenting()));
    });
  }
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
  headActions.append(presentControls.copyLinkButton, presentControls.printButton, presentControls.presentButton, disclosure);
  connector.append(titleLine, headActions);

  const projectFacts = node("p", "gantt-project-facts");
  const projectUpdates = node("details", "gantt-project-updates");
  const navigation = node("div", "work-tools gantt-navigation");
  if (projectView) {
    onRenderProjectFacts(projectFacts, projectUpdates);
    const card = link(uiText("Карточка проекта"), "#record/" + encodeURIComponent(id), "text-link");
    navigation.append(link(uiText("← Проекты и Гант"), "#activity", "back-link"), card);
  } else {
    navigation.append(link(uiText("← Все планы"), "#activity?view=plans", "back-link"), okrLink(ui, planId));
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

  intro.append(connector, context);
  return {intro, heading, total, presentKpi, projectFacts, projectUpdates, cycleDate, cycleStatus};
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
  const treeKeys = plan.tree.filter(entry => entry.kind === "result" || entry.kind === "outside").map(entry => entry.key);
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

function buildTimeGroup(ctx) {
  const {ui, projectView, period, setPeriod, fit, today, archive, closed, cursorLabel, onUpdateChart} = ctx;
  const {node, button, option} = ui;
  const timeGroup = node("div", "gantt-time-group");
  const zoom = node("select");
  for (const [value, title] of [
    ["fit", projectView ? uiText("Весь проект") : uiText("Весь план")],
    ["14", uiText("Две недели")],
    ["42", uiText("Шесть недель")],
    ["91", uiText("Квартал")],
    ["year", uiText("Год")],
  ]) zoom.append(option(value, title));
  zoom.dataset.control = "window"; zoom.setAttribute("aria-label", uiText("Окно шкалы"));
  zoom.value = period.zoom || "fit";
  zoom.addEventListener("change", () => onUpdateChart(() => {
    if (zoom.value === "fit") setPeriod(fit());
    else if (zoom.value === "year") setPeriod(calendarYear(period.start + Math.floor(period.size / 2)));
    else {
      const size = Number(zoom.value), center = period.start + Math.floor(period.size / 2);
      setPeriod({start: center - Math.floor(size / 2), size, zoom: zoom.value});
    }
  }, "window"));
  const travel = (title, label, id, fn) => {
    const b = button(title, "", () => onUpdateChart(fn, id));
    b.setAttribute("aria-label", label); b.title = label; b.dataset.control = id; return b;
  };
  const shift = direction => {
    if (period.zoom === "year") { setPeriod(calendarYear(period.start, direction)); return; }
    // Panning from a fitted plan enters a fixed window, so «Весь план» can reset it.
    const size = period.zoom ? period.size : 14;
    setPeriod({start: period.start + direction * size, size, zoom: String(size)});
  };
  timeGroup.append(zoom,
    travel("‹", uiText("Предыдущее окно"), "prev", () => shift(-1)),
    travel(cursorLabel, archive ? uiText("Показать дату архивной записи") : closed ? uiText("Показать дату закрытия") : uiText("Показать сегодня"), "today", () => {
      if (period.zoom === "year") { setPeriod(calendarYear(today)); return; }
      const size = period.zoom ? period.size : 14;
      setPeriod({start: today - Math.floor(size / 2), size, zoom: String(size)});
    }),
    travel("›", uiText("Следующее окно"), "next", () => shift(1)));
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
  const views = node("div", "gantt-mode-switch");
  views.setAttribute("role", "group");
  views.setAttribute("aria-label", projectView ? uiText("Представление проекта") : uiText("Представление плана"));
  for (const [value, title] of [["chart", uiText("Гант")], ["list", uiText("Таблица")]]) {
    const b = button(title, "", () => onUpdateChart(() => { setMode(value); }, value));
    b.dataset.control = value; b.setAttribute("aria-pressed", String(mode === value));
    views.append(b);
  }
  mainTools.append(views);

  const {filter, scopeRows} = buildScopeSelect(ctx);
  if (filter) mainTools.append(filter);
  const depthToggle = buildTreeDepthToggle(ctx);
  if (depthToggle) mainTools.append(depthToggle);

  const addWork = button(projectView ? uiText("+ Работа") : uiText("+ Веха"), "gantt-tool gantt-tool-accent gantt-add-milestone", () => {
    if (isBusy() || isDialogOpen() || presenting) return;
    newWorkForm(ui, plan, addWork, item => {
      onSetSelected(item.id);
      return onRefreshAfterEdit(projectView ? uiText("Работа добавлена в проект.") : uiText("Веха добавлена в план."));
    });
  });
  addWork.setAttribute("aria-label", projectView ? uiText("Добавить работу в проект") : uiText("Добавить веху"));
  if (!closed) mainTools.append(addWork);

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
