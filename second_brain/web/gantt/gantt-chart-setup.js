import {uiText} from "../shared/i18n.js";
import {isPopoverOpen} from "../shared/dom.js";
export {isPopoverOpen};
import {readStorage, writeStorage} from "../shared/storage.js";
import {editorDialogOpen} from "../shared/editor-dialog.js";
import {isDefaultLayers, layerPicker, positionPicker} from "./gantt-layers.js";
import {hasPresentationParam, isTypingTarget, readTitleColWidth} from "./gantt-present.js";
import {initiativeForm, initiativeTargets} from "./gantt-okr-forms.js";

const INSPECTOR_DOCK_STORAGE_KEY = "second-brain:gantt-inspector-dock";

export function readInspectorDock(fallback = "side") {
  const dock = readStorage(INSPECTOR_DOCK_STORAGE_KEY);
  return dock === "bottom" || dock === "side" ? dock : fallback;
}

export function writeInspectorDock(dock) {
  writeStorage(INSPECTOR_DOCK_STORAGE_KEY, dock);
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
    if (isPopoverOpen(layerPanel)) {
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
        if (isPopoverOpen(layerPanel)) positionPicker(layerButton, layerPanel);
      },
    },
  });

  return {layerButton, layerPanel, syncPicker, applyLayers, arrangePicker, isDisplayCustomized};
}

export async function addInitiativeForChart(ctx, trigger, resultId, {refreshAfterEdit, setSelected, reportError}) {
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

export function createChartStage(node) {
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
  return {stage, detailPlace, feedback, liveStatus, shareManual};
}

export function createChartState({
  ui, view, id, planId, projectView, source, vault, root, layers, dispose, initial,
  selectedId, query, clock, okrLayout, nodes, hasSelection, drawLinks,
}) {
  const defaultGrouping = projectView ? "none" : (initial.objectives?.length || initial.items.some(row => row.parentId)) ? "tree" : "direction";
  const ctx = {
    ui, view, id, planId, projectView, source, vault, root, layers, ...nodes, dispose,
    ...clock, okrLayout, plan: initial,
    selected: selectedId || query.get("row"),
    detail: null, inspector: null, selectedEntryKey: null, inspectorTrigger: null,
    rootKey: (projectView ? "project/" : "plan/") + id,
    defaultGrouping, grouping: defaultGrouping,
    mode: query.get("tab") === "list" ? "list" : "chart",
    refreshVersion: 0,
    scope: query.get("okr") || "",
    scopeRows: initial.items,
    dragging: false, overviewOpen: false, savedRefresh: null,
    presenting: hasPresentationParam(globalThis.location?.hash || ""),
    titleColWidth: readTitleColWidth(okrLayout),
    inspectorDock: readInspectorDock(okrLayout ? "bottom" : "side"),
    fitTickLabels: () => {},
  };
  ctx.isGroupSelection = key => Boolean(key && (key.startsWith("group/") || key.startsWith("objective/") || key.startsWith("result/") || key === ctx.rootKey));
  ctx.hasVisibleSelection = () => [...ctx.stage.querySelectorAll("[data-selection]")].some(control => control.dataset.selection === ctx.selected);
  if (ctx.selected && ["group/direction/", "group/project/"].some(p => ctx.selected.startsWith(p))
      && hasSelection(ctx.plan, ctx.selected, ctx.closed)) {
    ctx.grouping = ctx.selected.split("/")[1];
  }
  ctx.stage.style.setProperty("--gantt-title-col", ctx.titleColWidth + "%");
  view.classList.toggle("gantt-layout-side", ctx.inspectorDock === "side");
  ctx.sizing = new ResizeObserver(() => {
    ctx.fitTickLabels();
    drawLinks(ctx.stage, {layers, detail: ctx.detail, selected: ctx.selected});
  });
  return ctx;
}

export function setupLifecycleObservers(ctx, life, {
  refreshChartData = null,
  setPresentingMode = null,
  chooseSelection,
  jumpToToday = null,
  reportError = null,
  watchHash = true,
  watchFocus = true,
  isChartMode = () => ctx.mode === "chart",
}) {
  const {view, detailPlace, layerController, dispose} = ctx;
  if (typeof MutationObserver === "function" && view.parentNode) {
    const observer = new MutationObserver(() => {
      if (!view.isConnected) dispose();
    });
    observer.observe(view.parentNode, {childList: true});
    life.signal.addEventListener("abort", () => observer.disconnect(), {once: true});
  }
  if (typeof window !== "undefined") {
    if (watchHash) {
      window.addEventListener("hashchange", () => {
        if (!view.isConnected) { dispose(); return; }
        if (editorDialogOpen()) return;
        const route = (location.hash.slice(1) || "overview").split("?")[0];
        const [nextPage, nextId] = route.split("/");
        if (!nextId || (nextPage !== "plan" && nextPage !== "project-gantt")) dispose();
      }, {signal: life.signal});
    }
    window.addEventListener("resize", layerController.arrangePicker, {signal: life.signal});
    if (watchFocus && refreshChartData) {
      window.addEventListener("focus", () => {
        if (!view.isConnected) { dispose(); return; }
        if (!ctx.savedRefresh && !editorDialogOpen() && !ctx.dragging && !document.hidden) {
          refreshChartData(ctx).catch(error => reportError?.(ctx, error));
        }
      }, {signal: life.signal});
    }
    window.addEventListener("keydown", event => {
      if (event.defaultPrevented || event.repeat || event.isComposing) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (!view.isConnected || editorDialogOpen() || document.querySelector?.("dialog[open]")) return;
      if (isPopoverOpen(layerController.layerPanel)) return;
      if (event.key === "Escape" && !event.shiftKey) {
        if (ctx.presenting && setPresentingMode) { event.preventDefault(); setPresentingMode(ctx, false, {focus: true}); }
        else if (ctx.selected && !isTypingTarget(event.target)) { event.preventDefault(); chooseSelection(ctx, null); }
        return;
      }
      const isT = event.code === "KeyT" || String(event.key || "").toLowerCase() === "t";
      if (isT && !event.shiftKey && !isTypingTarget(event.target) && isChartMode() && jumpToToday) {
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

export function scheduleMidnight(ctx, life, updateCalendarDay) {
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
