import {uiText} from "../shared/i18n.js";
import {editorDialogOpen} from "../shared/editor-dialog.js";
import {fitWindow, namedQuarter, todayDay, zoomPeriod} from "./gantt-axis.js";
import {
  announceStatus, createShareControls, ganttHash, hasPresentationParam, isTypingTarget,
  readTitleColWidth, renderPresentSummary, syncPresentationButton, urlFor,
} from "./gantt-present.js";
import {
  buildGanttToolbar, closedStamp, createGanttIntro, createLayerController, readInspectorDock, resolvePlanClock,
} from "./gantt-toolbar.js";
import {initialFolds, renderGanttBoard, revealTaskInTree} from "./gantt-board.js";
import {buildGanttLegend, drawLinks, markSelection} from "./gantt-links.js";
import {initiativeIndex} from "./gantt-initiatives.js";
import {addPlanTask} from "./gantt-scope.js";
import {initiativeForm, initiativeTargets} from "./gantt-okr-forms.js";
import {
  drawInspector, endpoint, hasSelection, journalFor, readDetail, renderCycleLinks, renderProjectContextFacts,
} from "./gantt-inspector-host.js";
function reportError(ctx, error) {
  if (ctx.view.isConnected) {
    ctx.liveStatus.textContent = "";
    ctx.feedback.replaceChildren(ctx.ui.notice(error.message));
  }
}
function setSelected(ctx, id) {
  ctx.selected = id;
  history.replaceState(history.state, "", ctx.chartURL(id, ctx.scope));
}
async function addInitiative(ctx, trigger, resultId) {
  if (ctx.closed || ctx.presenting || ctx.savedRefresh || editorDialogOpen() || trigger.disabled) return;
  const {ui, plan} = ctx;
  const {cards, selected} = initiativeTargets(ctx, resultId);
  if (!cards.length) return;
  const version = ctx.refreshVersion;
  trigger.disabled = true;
  try {
    const {projects} = await ui.api("plan/okr-options?projectsOnly=1");
    if (!trigger.isConnected || ctx.plan !== plan || ctx.refreshVersion !== version || ctx.presenting || editorDialogOpen()) return;
    initiativeForm(ui, trigger, {
      cards, selected, projects, context: cards.length === 1 ? cards[0].title : plan.title,
      done: async saved => {
        const goal = plan.objectives.find(item => item.results.some(kr => kr.id === saved.resultId));
        if (ctx.scope && ![goal?.id, saved.resultId].includes(ctx.scope)) ctx.scope = "";
        for (const key of [ctx.rootKey, "objective/" + goal?.id, "result/" + saved.resultId]) ctx.folded.delete(key);
        ctx.selectedEntryKey = null;
        setSelected(ctx, saved.id);
        await refreshAfterEdit(ctx, uiText("Инициатива добавлена."));
        ctx.stage.querySelector(".is-selected")?.scrollIntoView({block: "nearest"});
      },
    });
  } catch (error) { reportError(ctx, error); }
  finally { trigger.disabled = false; }
}
function redrawChart(ctx) {
  const {ui, stage, layerController, introNodes} = ctx;
  const lastBoard = stage.querySelector(".gantt-board");
  const scrollTop = lastBoard?.scrollTop || 0, scrollLeft = lastBoard?.scrollLeft || 0;
  const toolbarLeft = stage.querySelector(".gantt-toolbar")?.scrollLeft || 0;
  const pickerOpen = layerController.layerPanel.matches(":popover-open");
  const pickerFocus = layerController.layerPanel.contains(document.activeElement) || document.activeElement === layerController.layerButton ? document.activeElement : null;
  const {controls, scopeRows} = buildGanttToolbar({
    ui, plan: ctx.plan, projectView: ctx.projectView, closed: ctx.closed, mode: ctx.mode,
    setMode: next => { ctx.mode = next; setSelected(ctx, ctx.selected); },
    grouping: ctx.grouping, inspectorDock: ctx.inspectorDock, layerController,
    isBusy: () => Boolean(ctx.savedRefresh), presenting: ctx.presenting, isDialogOpen: editorDialogOpen,
    getScope: () => ctx.scope, setScope: next => { ctx.scope = next; },
    getScopeRows: () => ctx.scopeRows,
    folded: ctx.folded, getSelected: () => ctx.selected,
    isGroupSelection: key => ctx.isGroupSelection(key), hasVisibleSelection: () => ctx.hasVisibleSelection(),
    period: ctx.period, setPeriod: next => { ctx.period = next; }, fit: ctx.fit,
    today: ctx.today, archive: ctx.archive, cursorLabel: ctx.cursorLabel,
    chartURL: (key, nextScope) => ctx.chartURL(key, nextScope),
    onUpdateChart: (action, control) => updateChart(ctx, action, control),
    onChoose: id => chooseSelection(ctx, id),
    onDrawInspector: pane => drawInspector(ctx.inspectorCtx(), pane),
    onSetSelected: id => setSelected(ctx, id),
    onAddInitiative: trigger => addInitiative(ctx, trigger),
    onAddTask: (trigger, done) => addPlanTask(ui, ctx.plan, trigger, done),
    onRefreshAfterEdit: message => refreshAfterEdit(ctx, message),
  });
  ctx.scopeRows = scopeRows;
  const boardResult = renderGanttBoard({
    ui, stage, plan: ctx.plan, projectView: ctx.projectView, mode: ctx.mode, okrLayout: ctx.okrLayout,
    grouping: ctx.grouping, scope: ctx.scope, scopeRows: ctx.scopeRows,
    folded: ctx.folded, rootKey: ctx.rootKey, period: ctx.period,
    today: ctx.today, hasStatusDay: ctx.hasStatusDay, cursorLabel: ctx.cursorLabel,
    closed: ctx.closed, presenting: ctx.presenting, sizing: ctx.sizing,
    getTitleColWidth: () => ctx.titleColWidth, setTitleColWidth: w => { ctx.titleColWidth = w; },
    setFitTickLabels: fn => { ctx.fitTickLabels = fn; },
    onFitTicks: () => ctx.fitTickLabels(),
    onDrawLinks: () => drawLinks(stage, {layers: ctx.layers, detail: ctx.detail, selected: ctx.selected}),
    onRedraw: () => redrawChart(ctx),
    onChoose: (id, proposal, keepFocus, entryKey) => chooseSelection(ctx, id, proposal, keepFocus, entryKey),
    onActivateRow: (event, id, entryKey) => activateRow(ctx, event, id, entryKey),
    onRefreshAfterEdit: message => refreshAfterEdit(ctx, message),
    isBusy: () => Boolean(ctx.savedRefresh),
    bumpRefreshVersion: () => { ++ctx.refreshVersion; },
    setDragging: val => { ctx.dragging = val; },
    onUpdateCalendarDay: () => updateCalendarDay(ctx),
  });
  ctx.scopeRows = boardResult.scopeRows;
  const legend = buildGanttLegend(ui, boardResult.body, {
    mode: ctx.mode, cursorVisible: boardResult.cursorVisible, cursorLabel: ctx.cursorLabel,
    today: ctx.today, projectDue: ctx.plan.project?.due,
  });
  renderPresentSummary(ui, {
    plan: ctx.plan, scopeRows: ctx.scopeRows, statusDay: boardResult.statusDay,
    total: introNodes.total, presentKpi: introNodes.presentKpi,
  });
  introNodes.updateHeader?.(ctx.plan, ctx.scope, ctx.period, controls.querySelector(".gantt-mode-switch"));
  stage.replaceChildren(controls, boardResult.board, legend);
  layerController.arrangePicker();
  controls.scrollLeft = toolbarLeft;
  if (pickerOpen && layerController.layerPanel.isConnected && !layerController.layerPanel.matches(":popover-open")) {
    layerController.layerPanel.showPopover();
  }
  if (pickerFocus?.isConnected && pickerFocus instanceof HTMLElement) pickerFocus.focus({preventScroll: true});
  layerController.applyLayers();
  boardResult.board.scrollTop = scrollTop;
  boardResult.board.scrollLeft = scrollLeft;
}
function updateChart(ctx, action, control) {
  action();
  redrawChart(ctx);
  if (control === "today") {
    const board = ctx.stage.querySelector(".gantt-board");
    const lane = ctx.stage.querySelector(".gantt-lane");
    if (lane && board.scrollWidth > board.clientWidth) {
      const titleWidth = ctx.stage.querySelector("th").offsetWidth;
      board.scrollLeft = lane.offsetWidth * ((ctx.today - ctx.period.start + 0.5) / ctx.period.size) - (board.clientWidth - titleWidth) / 2;
    }
  }
  if (control) ctx.view.querySelector('[data-control="' + control + '"]')?.focus({preventScroll: true});
}
async function refreshChartData(ctx, message = "") {
  const {ui, view, detailPlace, introNodes} = ctx;
  const sequence = ++ctx.refreshVersion;
  const fresh = await ui.api(ctx.source);
  if (!view.isConnected || sequence !== ctx.refreshVersion || editorDialogOpen()) return;
  if (!ctx.projectView && fresh.status !== ctx.plan.status) { ui.go(ctx.chartURL(ctx.selected)); return; }
  const task = ctx.selected && hasSelection(fresh, ctx.selected, ctx.closed)
    ? await readDetail(ui.api, {id: ctx.selected, data: fresh, projectView: ctx.projectView, closed: ctx.closed, planId: ctx.planId}).catch(error => {
      if (error.status !== 404) throw error;
      return null;
    })
    : null;
  if (!view.isConnected || sequence !== ctx.refreshVersion || editorDialogOpen()) return;
  const currentDay = ctx.closed ? ctx.today : todayDay();
  if (!message && ctx.today === currentDay && ctx.detail?.revision === task?.revision
    && JSON.stringify(ctx.detail?.relations) === JSON.stringify(task?.relations)
    && JSON.stringify(ctx.plan) === JSON.stringify(fresh)) return;
  ctx.today = currentDay;
  ctx.plan = fresh;
  if (ctx.closed) renderCycleLinks(ui, {plan: ctx.plan, root: ctx.root, archive: ctx.archive, cycleDate: introNodes.cycleDate, cycleStatus: introNodes.cycleStatus}, closedStamp);
  if (ctx.projectView) renderProjectContextFacts(ui, {plan: ctx.plan, id: ctx.id, vault: ctx.vault, projectFacts: introNodes.projectFacts, projectUpdates: introNodes.projectUpdates});
  if (!ctx.period.zoom) ctx.period = ctx.fit();
  introNodes.heading.textContent = ctx.plan.title;
  if (ctx.selected && ((!ctx.closed && !task) || !hasSelection(ctx.plan, ctx.selected, ctx.closed))) setSelected(ctx, null);
  ctx.detail = ctx.selected ? task : null;
  const pane = detailPlace.querySelector(".gantt-inspector")?.dataset.pane;
  const inspectorTop = detailPlace.scrollTop;
  redrawChart(ctx);
  drawInspector(ctx.inspectorCtx(), pane);
  detailPlace.scrollTop = inspectorTop;
  ctx.feedback.textContent = "";
  if (message) {
    announceStatus(ctx.liveStatus, message);
    detailPlace.querySelector(".gantt-inspector-head h2, .gantt-pane-heading h2")?.focus({preventScroll: true});
  }
}
async function refreshAfterEdit(ctx, message) {
  // The write has committed. Keep stale editors out of reach while the
  // chart reloads, and let row selections follow that reload.
  ctx.introNodes.intro.inert = ctx.detailPlace.inert = true;
  ctx.feedback.textContent = "";
  ctx.liveStatus.textContent = uiText("Перечитываем сохранённые данные…");
  ctx.savedRefresh = refreshChartData(ctx, message).catch(error => reportError(ctx, error));
  try { await ctx.savedRefresh; }
  finally {
    ctx.savedRefresh = null;
    ctx.introNodes.intro.inert = ctx.detailPlace.inert = false;
  }
  ctx.detailPlace.querySelector(".gantt-inspector-head h2, .gantt-pane-heading h2")?.focus({preventScroll: true});
}

async function chooseSelection(ctx, id, proposal, keepFocus = false, entryKey = null) {
  const {view, stage, detailPlace} = ctx;
  if (ctx.savedRefresh) await ctx.savedRefresh;
  if (!view.isConnected || editorDialogOpen()) return;
  const sequence = ++ctx.refreshVersion;
  if (id === ctx.selected && entryKey === ctx.selectedEntryKey && (ctx.detail || ctx.closed) && !proposal) return;
  const previous = ctx.selected;
  const current = () => view.isConnected && sequence === ctx.refreshVersion && !editorDialogOpen();
  try {
    const next = id ? await readDetail(ctx.ui.api, {id, data: ctx.plan, projectView: ctx.projectView, closed: ctx.closed, planId: ctx.planId}) : null;
    if (!current()) return;
    setSelected(ctx, id);
    if (id) ctx.inspectorTrigger = null;
    ctx.selectedEntryKey = entryKey;
    ctx.detail = next;
    ctx.feedback.textContent = "";
    ctx.liveStatus.textContent = "";
    ctx.shareControls.clearShareManual();
    const row = ctx.plan.items.find(item => item.id === id);
    if (row && ![...stage.querySelectorAll("tr[data-task]")].some(tr => tr.dataset.task === id)) {
      revealTaskInTree(ctx.plan, ctx.scope, ctx.folded, ctx.rootKey, ctx.grouping, id);
      redrawChart(ctx);
    } else {
      markSelection(ctx.ui, stage, selectionState(ctx));
    }
    const showMembers = proposal?.field === "members";
    drawInspector(ctx.inspectorCtx(), showMembers ? "work" : undefined);
    if (row) stage.querySelector(".is-selected")?.scrollIntoView({block: "nearest"});
    detailPlace.scrollTop = 0;
    if (showMembers) detailPlace.querySelector(".gantt-initiative-members")?.focus();
    else if (proposal?.field === "readiness") ctx.inspector.readinessForm(proposal.trigger);
    else if (proposal) ctx.inspector.dateForm(proposal);
    else if (!id && previous) {
      const previousRow = initiativeIndex(ctx.plan).owners.get(previous)?.id || previous;
      const rowControl = [...stage.querySelectorAll("[data-selection]")].find(control => control.dataset.selection === previousRow);
      (ctx.inspectorTrigger?.isConnected ? ctx.inspectorTrigger : rowControl)?.focus({preventScroll: true});
      ctx.inspectorTrigger = null;
    } else if (id && !keepFocus && window.matchMedia("(max-width: 680px)").matches) {
      detailPlace.querySelector("h2")?.focus({preventScroll: true});
    }
  } catch (error) { if (current()) reportError(ctx, error); }
}

function selectionState(ctx) {
  const owner = initiativeIndex(ctx.plan).owners.get(ctx.selected);
  return {selected: ctx.selected, ownerId: owner?.id, detail: ctx.detail, mode: ctx.mode, layers: ctx.layers};
}

async function activateRow(ctx, event, id, entryKey = null) {
  const trigger = event.currentTarget;
  const keyboard = event.detail === 0;
  await chooseSelection(ctx, id, undefined, keyboard, entryKey);
  if (keyboard && ctx.selected === id && ctx.view.isConnected) {
    ctx.inspectorTrigger = trigger;
    ctx.detailPlace.querySelector("h2")?.focus({preventScroll: true});
  }
}

function setPresentingMode(ctx, next, {focus = false} = {}) {
  const {ui, view, detailPlace, shareControls, layerController, stage} = ctx;
  if (!view.isConnected || ctx.savedRefresh || editorDialogOpen()) return;
  const target = Boolean(next);
  if (target === ctx.presenting) return;
  ctx.presenting = target;
  shareControls.clearShareManual();
  syncPresentationButton(ui, {view, presentButton: shareControls.presentButton, presenting: ctx.presenting});
  history.replaceState(history.state, "", ctx.chartURL(ctx.selected, ctx.scope, ctx.presenting));
  const pane = detailPlace.querySelector(".gantt-inspector")?.dataset.pane;
  const inspectorTop = detailPlace.scrollTop;
  redrawChart(ctx);
  drawInspector(ctx.inspectorCtx(), pane);
  detailPlace.scrollTop = inspectorTop;
  layerController.arrangePicker();
  ctx.fitTickLabels();
  drawLinks(stage, {layers: ctx.layers, detail: ctx.detail, selected: ctx.selected});
  if (focus) shareControls.presentButton.focus({preventScroll: true});
}

function jumpToToday(ctx) {
  if (ctx.mode !== "chart") return;
  updateChart(ctx, () => {
    ctx.period = zoomPeriod("today", ctx.period, ctx.fit, ctx.today);
  }, "today");
}

function updateCalendarDay(ctx) {
  if (ctx.closed || ctx.dragging) return;
  const currentDay = todayDay();
  if (currentDay === ctx.today) return;
  ctx.today = currentDay;
  if (!ctx.period.zoom) ctx.period = ctx.fit();
  redrawChart(ctx);
  if (!ctx.selected) drawInspector(ctx.inspectorCtx());
}

function setupLifecycleObservers(ctx, life) {
  const {view, detailPlace, layerController, dispose} = ctx;
  if (typeof MutationObserver === "function" && view.parentNode) {
    const observer = new MutationObserver(() => {
      if (!view.isConnected) dispose();
    });
    observer.observe(view.parentNode, {childList: true});
    life.signal.addEventListener("abort", () => observer.disconnect(), {once: true});
  }
  if (typeof window !== "undefined") {
    window.addEventListener("hashchange", () => {
      if (!view.isConnected) { dispose(); return; }
      if (editorDialogOpen()) return;
      const route = (location.hash.slice(1) || "overview").split("?")[0];
      const [nextPage, nextId] = route.split("/");
      if (!nextId || (nextPage !== "plan" && nextPage !== "project-gantt")) dispose();
    }, {signal: life.signal});
    window.addEventListener("resize", layerController.arrangePicker, {signal: life.signal});
    window.addEventListener("focus", () => {
      if (!view.isConnected) { dispose(); return; }
      if (!ctx.savedRefresh && !editorDialogOpen() && !ctx.dragging && !document.hidden) {
        refreshChartData(ctx).catch(error => reportError(ctx, error));
      }
    }, {signal: life.signal});
    window.addEventListener("keydown", event => {
      if (event.defaultPrevented || event.repeat || event.isComposing) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (!view.isConnected || editorDialogOpen() || document.querySelector?.("dialog[open]")) return;
      let pickerOpen = false;
      try { pickerOpen = Boolean(layerController.layerPanel.matches?.(":popover-open")); } catch {}
      if (pickerOpen) return;
      if (event.key === "Escape" && !event.shiftKey) {
        if (ctx.presenting) { event.preventDefault(); setPresentingMode(ctx, false, {focus: true}); }
        else if (ctx.selected && !isTypingTarget(event.target)) { event.preventDefault(); chooseSelection(ctx, null); }
        return;
      }
      const isT = event.code === "KeyT" || String(event.key || "").toLowerCase() === "t";
      if (isT && !event.shiftKey && !isTypingTarget(event.target) && ctx.mode === "chart") {
        event.preventDefault();
        jumpToToday(ctx);
      }
    }, {signal: life.signal});
  }
  detailPlace.addEventListener("keydown", event => {
    if (event.key === "Escape" && ctx.selected && !event.defaultPrevented && !editorDialogOpen()) {
      event.preventDefault();
      chooseSelection(ctx, null);
    }
  }, {signal: life.signal});
}

function scheduleMidnight(ctx, life) {
  if (ctx.closed) return;
  let timer;
  const arm = () => {
    const now = new Date();
    const midnight = new Date(now);
    midnight.setHours(24, 0, 0, 0);
    timer = setTimeout(() => {
      if (!ctx.view.isConnected) return;
      updateCalendarDay(ctx);
      arm();
    }, midnight.getTime() - now.getTime());
  };
  arm();
  life.signal.addEventListener("abort", () => clearTimeout(timer), {once: true});
}

export async function openGanttChart(ui, view, id, selectedId, page, layers, {okrLink = null, setDispose = null} = {}) {
  const {node, api} = ui;
  const projectView = page === "project-gantt";
  const planId = projectView ? null : id;
  const query = new URLSearchParams(globalThis.location?.hash.split("?")[1] || "");
  let source = endpoint(projectView ? "plan/project-gantt" : "plan", id);
  if (!projectView) for (const field of ["asOf","metricMonth"]) {
    if (query.get(field)) source += "&" + field + "=" + encodeURIComponent(query.get(field));
  }
  const life = new AbortController();
  life.signal.addEventListener("abort", () => {
    globalThis.document?.body?.classList?.remove("gantt-present", "gantt-resizing");
    view.classList?.remove("gantt-layout-side", "has-detail", "gantt-okr-layout");
  }, {once: true});
  const dispose = () => life.abort();
  setDispose?.(dispose);

  const [catalog, initial] = await Promise.all([projectView ? null : api("plans"), api(source)]);
  if (!view.isConnected) return;
  view.classList.add("gantt-workspace");
  const {name: vault, root} = catalog || initial;
  const {closed, archive, today, hasStatusDay, cursorLabel} = resolvePlanClock(initial, projectView, todayDay);
  const okrLayout = Boolean(!projectView && !closed && initial.objectives?.length);
  view.classList.toggle("gantt-okr-layout", okrLayout);
  const defaultGrouping = projectView ? "none" : (initial.objectives?.length || initial.items.some(row => row.parentId)) ? "tree" : "direction";
  const stage = node("section", "gantt-stage");
  const detailPlace = node("div", "gantt-detail-place");
  detailPlace.setAttribute("role", "region");
  detailPlace.setAttribute("aria-label", uiText("Подробности Ганта"));
  detailPlace.tabIndex = 0;
  const feedback = node("p", "gantt-status");
  feedback.setAttribute("role", "status");
  const liveStatus = node("div", "sr-only");
  liveStatus.setAttribute("role", "status");
  const shareManual = node("div", "copy-box-manual gantt-share-manual");
  shareManual.hidden = true;

  const ctx = {
    ui, view, id, planId, projectView, source, vault, root, layers, stage, detailPlace, feedback, liveStatus, shareManual, dispose,
    closed, archive, today, hasStatusDay, cursorLabel, okrLayout, plan: initial,
    selected: selectedId || query.get("row"),
    detail: null, inspector: null, selectedEntryKey: null, inspectorTrigger: null,
    rootKey: (projectView ? "project/" : "plan/") + id,
    defaultGrouping, grouping: defaultGrouping,
    mode: query.get("tab") === "list" ? "list" : "chart",
    refreshVersion: 0,
    scope: query.get("okr") || "",
    scopeRows: initial.items,
    dragging: false, overviewOpen: false, savedRefresh: null,
    presenting: hasPresentationParam(location.hash),
    titleColWidth: readTitleColWidth(okrLayout),
    inspectorDock: readInspectorDock(okrLayout ? "bottom" : "side"),
    fitTickLabels: () => {},
    fit: () => fitWindow(ctx.plan.items, ctx.today, ctx.plan.project, ctx.plan.objectives),
  };
  ctx.period = (okrLayout && namedQuarter(initial.title)) || ctx.fit();
  ctx.isGroupSelection = key => Boolean(key && (key.startsWith("group/") || key.startsWith("objective/") || key.startsWith("result/") || key === ctx.rootKey));
  ctx.hasVisibleSelection = () => [...stage.querySelectorAll("[data-selection]")].some(control => control.dataset.selection === ctx.selected);
  ctx.chartURL = (key, nextScope = ctx.scope, present = ctx.presenting) => {
    const group = hasSelection(ctx.plan, key, ctx.closed) && !ctx.plan.items.some(r => r.id === key);
    const hash = ganttHash({id, projectView, task: key, scope: nextScope, group, present});
    const params = new URLSearchParams();
    if (ctx.mode === "list" && !projectView) params.set("tab", "list");
    if (!projectView) for (const field of ["asOf","metricMonth","legacy"]) {
      if (query.get(field)) params.set(field, query.get(field));
    }
    return params.size ? hash + (hash.includes("?") ? "&" : "?") + params : hash;
  };
  ctx.folded = initialFolds(ctx.plan, ctx.scope, ctx.selected);
  if (ctx.selected && ["group/direction/", "group/project/"].some(p => ctx.selected.startsWith(p))
      && hasSelection(ctx.plan, ctx.selected, ctx.closed)) {
    ctx.grouping = ctx.selected.split("/")[1];
  }
  stage.style.setProperty("--gantt-title-col", ctx.titleColWidth + "%");
  view.classList.toggle("gantt-layout-side", ctx.inspectorDock === "side");

  ctx.sizing = new ResizeObserver(() => {
    ctx.fitTickLabels();
    drawLinks(stage, {layers, detail: ctx.detail, selected: ctx.selected});
  });
  life.signal.addEventListener("abort", () => ctx.sizing.disconnect(), {once: true});

  ctx.layerController = createLayerController({
    ui, view, stage, plan: ctx.plan, layers, cursorLabel: ctx.cursorLabel, projectView, defaultGrouping,
    getMode: () => ctx.mode, getGrouping: () => ctx.grouping, setGrouping: g => { ctx.grouping = g; },
    getDock: () => ctx.inspectorDock, setDock: d => { ctx.inspectorDock = d; },
    getSelected: () => ctx.selected,
    getTitleColWidth: () => ctx.titleColWidth,
    isGroupSelection: key => Boolean(key && !ctx.plan.items.some(r => r.id === key) && hasSelection(ctx.plan, key, ctx.closed)),
    hasVisibleSelection: ctx.hasVisibleSelection,
    isDialogOpen: editorDialogOpen,
    onUpdateChart: (action, control) => updateChart(ctx, action, control),
    onDeselect: () => chooseSelection(ctx, null),
    onFitTicks: () => ctx.fitTickLabels(),
    onDrawLinks: () => drawLinks(stage, {layers, detail: ctx.detail, selected: ctx.selected}),
    onMarkSelection: () => markSelection(ui, stage, selectionState(ctx)),
  });
  ctx.shareControls = createShareControls(ui, {
    view, feedback, liveStatus, shareManual,
    getShareHash: () => ctx.chartURL(ctx.selected, ctx.scope, ctx.presenting),
    onTogglePresent: () => setPresentingMode(ctx, !ctx.presenting, {focus: true}),
  });
  ctx.introNodes = createGanttIntro({
    ui, plan: ctx.plan, catalog, id, planId, vault, root, projectView, closed: ctx.closed, query, okrLayout,
    openPlan: () => chooseSelection(ctx, ctx.rootKey),
    getPlan: () => ctx.plan, getPresenting: () => ctx.presenting,
    getSelected: () => ctx.selected,
    isDialogOpen: editorDialogOpen,
    onRefresh: message => refreshChartData(ctx, message).catch(error => reportError(ctx, error)),
    onRefreshAfterEdit: message => refreshAfterEdit(ctx, message),
    onRenderProjectFacts: (projectFacts, projectUpdates) => renderProjectContextFacts(ui, {plan: ctx.plan, id, vault, projectFacts, projectUpdates}),
    onRenderCycleLinks: (cycleDate, cycleStatus) => renderCycleLinks(ui, {plan: ctx.plan, root, archive: ctx.archive, cycleDate, cycleStatus}, closedStamp),
    presentControls: ctx.shareControls, okrLink, urlFor,
    chartURL: (key, nextScope, present) => ctx.chartURL(key, nextScope, present),
  });
  ctx.inspectorCtx = () => ({
    ui, view, stage, detailPlace, plan: ctx.plan, detail: ctx.detail,
    selected: ctx.selected, selectedEntryKey: ctx.selectedEntryKey,
    closed: ctx.closed, presenting: ctx.presenting, projectView, id, planId, vault, root,
    archive: ctx.archive, today: ctx.today, grouping: ctx.grouping, scope: ctx.scope,
    scopeRows: ctx.scopeRows, folded: ctx.folded, overviewOpen: ctx.overviewOpen,
    getGrouping: () => ctx.grouping, getScope: () => ctx.scope, getScopeRows: () => ctx.scopeRows,
    isDialogOpen: editorDialogOpen,
    setOverviewOpen: val => { ctx.overviewOpen = val; },
    setScope: val => { ctx.scope = val; },
    setInspector: val => { ctx.inspector = val; },
    addInitiative: (trigger, kr) => addInitiative(ctx, trigger, kr),
    choose: (targetId, proposal, keepFocus, entryKey) => chooseSelection(ctx, targetId, proposal, keepFocus, entryKey),
    redrawChart: () => redrawChart(ctx),
    refreshAfterEdit: message => refreshAfterEdit(ctx, message),
    urlFor,
    revealTask: (tree, targetId, foldedSet) => revealTaskInTree(ctx.plan, "", foldedSet, ctx.rootKey, ctx.grouping, targetId),
  });

  view.append(ctx.introNodes.intro, stage, detailPlace, feedback, liveStatus, shareManual);
  syncPresentationButton(ui, {view, presentButton: ctx.shareControls.presentButton, presenting: ctx.presenting});
  setupLifecycleObservers(ctx, life);

  if (ctx.selected && hasSelection(ctx.plan, ctx.selected, ctx.closed)) {
    ctx.detail = await readDetail(api, {id: ctx.selected, data: ctx.plan, projectView, closed: ctx.closed, planId});
  } else if (ctx.selected) {
    setSelected(ctx, null);
  }
  if (view.isConnected) {
    redrawChart(ctx);
    drawInspector(ctx.inspectorCtx());
    if (ctx.selected) stage.querySelector(".is-selected")?.scrollIntoView({block: okrLayout ? "nearest" : "center"});
    scheduleMidnight(ctx, life);
  }
}
