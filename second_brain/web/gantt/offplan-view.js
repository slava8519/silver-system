import {uiText} from "../shared/i18n.js";
import {editorDialogOpen} from "../shared/editor-dialog.js";
import {todayDay} from "./gantt-axis.js";
import {announceStatus, createShareControls, isTypingTarget, readTitleColWidth} from "./gantt-present.js";
import {createLayerController, createPlanChooser, readInspectorDock} from "./gantt-toolbar.js";
import {buildOffplanToolbar, offplanFitWindow, offplanZoomPeriod, renderOffplanTimeline} from "./offplan-timeline.js";
import {renderOffplanSuggestions} from "./offplan-suggestions.js";
import {drawOffplanInspector, findOffplanSelection, readOffplanDetail, renderOffplanHoverPreview} from "./offplan-inspector.js";

function offplanHash(state, selected) {
  const q = new URLSearchParams();
  if (state.tab === "suggestions") q.set("tab", "suggestions");
  else if (state.mode === "list") q.set("mode", "list");
  if (state.selectedDirection) q.set("direction", state.selectedDirection);
  if (state.tab !== "suggestions" && state.includeStandalone) q.set("standalone", "1");
  if (state.tab !== "suggestions" && state.includeCompleted) q.set("completed", "1");
  if (state.tab !== "suggestions" && selected) q.set("selected", selected);
  return "#offplan-gantt" + (q.size ? "?" + q : "");
}

function syncOffplanUrl(ctx) {
  const next = offplanHash(ctx.state, ctx.selected);
  if (next !== location.hash) history.replaceState(history.state, "", next);
}

function suggestionsTotal(suggestions) {
  return (suggestions?.projectCandidates?.length || 0) + (suggestions?.okrCandidates?.length || 0);
}

function markOffplanSelection(stage, selected) {
  for (const control of stage.querySelectorAll("[data-selection]")) {
    const active = control.dataset.selection === selected;
    control.setAttribute("aria-pressed", String(active));
    control.closest?.("tr")?.classList?.toggle("is-selected", active);
  }
}

function createOffplanIntro(ctx) {
  const {ui, data, state, shareControls, okrLink} = ctx;
  const {node, link, button, counted, go} = ui;
  const isSug = state.tab === "suggestions";
  const planSwitch = createPlanChooser(ui, {
    items: data.activePlans || [],
    value: isSug ? "__suggestions__" : "__offplan__",
    ariaLabel: uiText("Перейти к Ганту"),
    isDialogOpen: editorDialogOpen,
    onSelect: val => {
      if (val === "__offplan__") switchOffplanView(ctx, state.mode || "chart");
      else if (val === "__suggestions__") switchOffplanView(ctx, "suggestions");
      else if (val) go("#plan/" + encodeURIComponent(val));
    },
  });
  const titlePicker = node("div", "gantt-title-picker");
  const titleText = isSug ? uiText("Предложения: проекты и КР") : uiText("Проекты вне планов");
  titlePicker.append(node("h1", "work-title", titleText), planSwitch);

  const projCands = ctx.suggestions?.projectCandidates?.length || 0;
  const okrCands = ctx.suggestions?.okrCandidates?.length || 0;
  const totalText = isSug && !ctx.suggestions ? uiText("Предложения недоступны") : isSug
    ? counted(projCands, [uiText("кандидат в проект"), uiText("кандидата в проекты"), uiText("кандидатов в проекты")])
      + " · " + counted(okrCands, [uiText("кандидат в КР"), uiText("кандидата в КР"), uiText("кандидатов в КР")])
    : counted(data.summary?.offplanProjectCount || 0, [uiText("внеплановый проект"), uiText("внеплановых проекта"), uiText("внеплановых проектов")])
      + (data.standaloneResults?.length ? " · " + data.standaloneResults.length + " " + uiText("КР") : "")
      + " · " + counted(data.summary?.offplanTaskCount || 0, [uiText("работа"), uiText("работы"), uiText("работ")]);
  const total = node("span", "gantt-total", totalText);
  const titleLine = node("div", "gantt-title-line");
  titleLine.append(titlePicker, total);

  const context = node("div", "gantt-plan-context");
  context.id = "gantt-plan-context";
  context.hidden = !ctx.contextOpen;
  const disclosure = button(uiText("О разделе"), "gantt-tool gantt-tool-ghost gantt-context-toggle", () => {
    ctx.contextOpen = !ctx.contextOpen;
    context.hidden = !ctx.contextOpen;
    disclosure.setAttribute("aria-expanded", String(ctx.contextOpen));
  });
  disclosure.setAttribute("aria-controls", context.id);
  disclosure.setAttribute("aria-expanded", String(ctx.contextOpen));

  const headActions = node("div", "gantt-head-actions");
  headActions.append(shareControls.copyLinkButton, disclosure);
  const newHref = "#new/project" + (state.selectedDirection ? "?" + new URLSearchParams({direction: state.selectedDirection}) : "");
  headActions.append(link(uiText("+ Проект"), newHref, "gantt-tool gantt-tool-accent"));
  const heading = node("div", "gantt-heading");
  heading.append(titleLine, headActions);

  const actions = node("div", "work-tools gantt-plan-actions");
  actions.append(button(uiText("Обновить"), "button button-secondary", () =>
    ctx.load(false, uiText("Данные обновлены.")).catch(error => ctx.feedback.replaceChildren(ui.notice(error.message)))));

  const navRow = node("div", "work-tools gantt-navigation");
  navRow.append(link(uiText("← Проекты и Гант"), "#activity", "back-link"));
  const okrQuick = (data.activePlans || []).find(p => p.hasOKR);
  if (okrQuick) {
    navRow.append(okrLink
      ? okrLink(ui, okrQuick.id)
      : link(uiText("OKR: ") + okrQuick.title, "#okr?plan=" + encodeURIComponent(okrQuick.id), "text-link"));
  }
  const vaultName = node("span", "gantt-vault-name",
    (data.name ? data.name + " · " : "") + uiText("Вне основной отчётности OKR"));
  context.append(vaultName, actions, navRow);

  const intro = node("header", "gantt-intro");
  intro.append(heading, context);
  return intro;
}

function redrawOffplan(ctx) {
  const {ui, view, stage, detailPlace, data, suggestions, state, layerController} = ctx;
  if (!view.isConnected || !data) return;
  const lastBoard = stage.querySelector(".gantt-board");
  const scrollTop = lastBoard?.scrollTop || 0, scrollLeft = lastBoard?.scrollLeft || 0;
  const toolbarLeft = stage.querySelector(".gantt-toolbar")?.scrollLeft || 0;
  let pickerOpen = false;
  try { pickerOpen = Boolean(layerController.layerPanel.matches?.(":popover-open")); } catch {}

  const intro = createOffplanIntro(ctx);
  if (ctx.introEl?.isConnected) ctx.introEl.replaceWith(intro);
  else view.prepend(intro);
  ctx.introEl = intro;

  const sugCount = suggestionsTotal(suggestions);
  const isSug = state.tab === "suggestions";
  const commonToolbar = {
    ui, data, state, mode: state.mode, tab: state.tab, period: ctx.period, today: ctx.today,
    suggestionsCount: sugCount, inspectorDock: ctx.inspectorDock, layerController,
    onSwitchView: key => switchOffplanView(ctx, key),
    onChangeFilter: () => {
      syncOffplanUrl(ctx);
      ctx.load(true).catch(err => { ctx.feedback.replaceChildren(ui.notice(err.message)); });
    },
    onPeriodChange: (nextPeriod, control) => {
      ctx.period = nextPeriod;
      redrawOffplan(ctx);
      if (control) stage.querySelector('[data-control="' + control + '"]')?.focus({preventScroll: true});
    },
    onZoom: z => {
      ctx.period = offplanZoomPeriod(z, ctx.period, data, ctx.today);
      redrawOffplan(ctx);
    },
  };

  if (isSug) {
    ctx.sizing?.disconnect();
    const toolbar = buildOffplanToolbar(commonToolbar);
    const board = ui.node("div", "offplan-suggestions-board");
    if (suggestions) {
      renderOffplanSuggestions(ui, board, suggestions, resetPeriod => ctx.load(resetPeriod), {showEmpty: true});
    } else {
      const retry = ui.button(uiText("Повторить загрузку"), "button button-secondary", async () => {
        retry.disabled = true;
        try { await ctx.load(); }
        catch (error) { ctx.feedback.replaceChildren(ui.notice(error.message)); }
        finally { retry.disabled = false; }
      });
      board.append(ui.notice(uiText("Не удалось загрузить предложения. Остальные данные Ганта доступны.")), retry);
    }
    stage.replaceChildren(toolbar, board);
    detailPlace.hidden = true;
    view.classList.remove("has-detail");
    detailPlace.classList.remove("has-selected");
    return;
  }

  detailPlace.hidden = false;
  const result = renderOffplanTimeline({
    ...commonToolbar,
    selected: ctx.selected,
    sizing: ctx.sizing,
    getTitleColWidth: () => ctx.titleColWidth,
    setTitleColWidth: w => { ctx.titleColWidth = w; },
    onFitTicks: () => ctx.fitTickLabels(),
    onSelect: (key, proposal, keepFocus) => chooseSelection(ctx, key, proposal, keepFocus),
    onHover: key => handleHover(ctx, key),
    onDraw: () => redrawOffplan(ctx),
  }, stage);
  ctx.fitTickLabels = result.fitTickLabels;
  layerController.arrangePicker();
  const nextToolbar = stage.querySelector(".gantt-toolbar");
  if (nextToolbar) nextToolbar.scrollLeft = toolbarLeft;
  if (pickerOpen && layerController.layerPanel.isConnected && !layerController.layerPanel.matches?.(":popover-open")) {
    layerController.layerPanel.showPopover?.();
  }
  layerController.applyLayers();
  if (result.board) {
    result.board.scrollTop = scrollTop;
    result.board.scrollLeft = scrollLeft;
  }
  drawOffplanInspector(ctx.inspectorCtx(), detailPlace.querySelector(".gantt-inspector")?.dataset.pane);
}

function switchOffplanView(ctx, key) {
  if (key === "suggestions") {
    ctx.state.tab = "suggestions";
  } else {
    ctx.state.tab = "gantt";
    ctx.state.mode = key === "list" ? "list" : "chart";
  }
  ctx.hovered = null;
  syncOffplanUrl(ctx);
  redrawOffplan(ctx);
  ctx.stage.querySelector('[data-control="' + key + '"]')?.focus({preventScroll: true});
}

function handleHover(ctx, key) {
  if (ctx.selected || ctx.state.tab === "suggestions" || ctx.overviewOpen) return;
  if (ctx.hovered === key) return;
  ctx.hovered = key;
  renderOffplanHoverPreview(ctx.inspectorCtx(), key);
}

async function chooseSelection(ctx, key, proposal = null, keepFocus = false) {
  const {view, stage, detailPlace, data} = ctx;
  if (!view.isConnected || editorDialogOpen()) return;
  const seq = ++ctx.selectSeq;
  if (!key) {
    const previous = ctx.selected;
    ctx.selected = null;
    ctx.detail = null;
    ctx.hovered = null;
    syncOffplanUrl(ctx);
    markOffplanSelection(stage, null);
    drawOffplanInspector(ctx.inspectorCtx());
    if (previous) {
      [...stage.querySelectorAll("[data-selection]")].find(c => c.dataset.selection === previous)?.focus({preventScroll: true});
    }
    return;
  }
  const selection = findOffplanSelection(data, key);
  if (!selection) return;
  if (selection.key === ctx.selected && ctx.detail && !proposal) return;
  const current = () => view.isConnected && seq === ctx.selectSeq && !editorDialogOpen();
  try {
    const detail = await readOffplanDetail(ctx.ui.api, selection);
    if (!current()) return;
    ctx.selected = selection.key;
    ctx.detail = detail;
    ctx.hovered = null;
    ctx.feedback.textContent = "";
    syncOffplanUrl(ctx);
    markOffplanSelection(stage, ctx.selected);
    drawOffplanInspector(ctx.inspectorCtx());
    detailPlace.scrollTop = 0;
    if (proposal?.field === "readiness") ctx.inspector?.readinessForm?.(proposal.trigger);
    else if (keepFocus) detailPlace.querySelector("h2")?.focus({preventScroll: true});
  } catch (error) {
    if (current()) ctx.feedback.replaceChildren(ctx.ui.notice(error.message));
  }
}

function setupOffplanListeners(ctx, life) {
  const {view, detailPlace, layerController, dispose} = ctx;
  if (typeof MutationObserver === "function" && view.parentNode) {
    const observer = new MutationObserver(() => { if (!view.isConnected) dispose(); });
    observer.observe(view.parentNode, {childList: true});
    life.signal.addEventListener("abort", () => observer.disconnect(), {once: true});
  }
  if (typeof window !== "undefined") {
    window.addEventListener("resize", layerController.arrangePicker, {signal: life.signal});
    window.addEventListener("keydown", event => {
      if (event.defaultPrevented || event.repeat || event.isComposing) return;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (!view.isConnected || editorDialogOpen() || document.querySelector?.("dialog[open]")) return;
      if (event.key === "Escape" && !event.shiftKey && ctx.selected && !isTypingTarget(event.target)) {
        event.preventDefault();
        chooseSelection(ctx, null);
        return;
      }
      const isT = event.code === "KeyT" || String(event.key || "").toLowerCase() === "t";
      if (isT && !event.shiftKey && !isTypingTarget(event.target) && ctx.state.tab !== "suggestions" && ctx.state.mode === "chart") {
        event.preventDefault();
        ctx.period = offplanZoomPeriod("today", ctx.period, ctx.data, ctx.today);
        redrawOffplan(ctx);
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

export async function offplanGanttView(ui, view, layers = new Set(["range", "now", "due"]), {okrLink = null, setDispose = null} = {}) {
  const {api, node, notice} = ui;
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  const life = new AbortController();
  life.signal.addEventListener("abort", () => {
    globalThis.document?.body?.classList?.remove("gantt-resizing");
    view.classList?.remove("gantt-layout-side", "has-detail");
  }, {once: true});
  const dispose = () => life.abort();
  setDispose?.(dispose);

  const state = {
    tab: params.get("tab") === "suggestions" ? "suggestions" : "gantt",
    mode: params.get("mode") === "list" ? "list" : "chart",
    selectedDirection: params.get("direction") || "",
    includeStandalone: params.get("standalone") === "1",
    includeCompleted: params.get("completed") === "1",
    collapsedDirs: new Set(),
    collapsedProjects: new Set(),
  };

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
    ui, view, stage, detailPlace, feedback, liveStatus, shareManual, state, layers, okrLink, dispose,
    today: todayDay(), period: null, data: null, suggestions: null, introEl: null,
    selected: params.get("selected") || null, detail: null, inspector: null, hovered: null,
    contextOpen: false, overviewOpen: false, selectSeq: 0, loadSeq: 0,
    titleColWidth: readTitleColWidth(),
    inspectorDock: readInspectorDock(),
    fitTickLabels: () => {},
    sizing: typeof ResizeObserver === "function" ? new ResizeObserver(() => ctx.fitTickLabels()) : null,
    inspectorCtx: () => ({
      ui, view, detailPlace, data: ctx.data, state: ctx.state, today: ctx.today,
      selected: ctx.selected, detail: ctx.detail, hovered: ctx.hovered,
      overviewOpen: ctx.overviewOpen,
      setOverviewOpen: val => { ctx.overviewOpen = val; },
      setInspector: val => { ctx.inspector = val; },
      onSelect: (key, proposal, keepFocus) => chooseSelection(ctx, key, proposal, keepFocus),
      onReload: (resetPeriod, message) => ctx.load(resetPeriod, message),
    }),
    async load(resetPeriod = false, message = "") {
      const seq = ++ctx.loadSeq;
      const current = () => view.isConnected && seq === ctx.loadSeq;
      ++ctx.selectSeq;
      const q = new URLSearchParams();
      if (state.selectedDirection) q.set("direction", state.selectedDirection);
      if (state.includeStandalone) q.set("includeStandalone", "1");
      if (state.includeCompleted) q.set("includeCompleted", "1");
      const sq = new URLSearchParams({limit: "15"});
      if (state.selectedDirection) sq.set("direction", state.selectedDirection);
      try {
        const [ganttData, sugData] = await Promise.all([
          api("plan/offplan-gantt" + (q.size ? "?" + q : "")),
          api("plan/suggestions?" + sq).catch(() => null),
        ]);
        if (!current()) return;
        const selected = ctx.selected;
        const match = selected && findOffplanSelection(ganttData, selected);
        const detail = match ? await readOffplanDetail(api, match).catch(() => null) : null;
        if (!current()) return;
        ++ctx.selectSeq;
        ctx.data = ganttData;
        ctx.suggestions = sugData;
        if (!ctx.period || resetPeriod) ctx.period = offplanFitWindow(ganttData, ctx.today);
        if (ctx.selected === selected) ctx.detail = detail;
        if (ctx.selected && !findOffplanSelection(ganttData, ctx.selected)) {
          ctx.selected = null;
          ctx.detail = null;
          syncOffplanUrl(ctx);
        }
        ctx.feedback.replaceChildren();
        redrawOffplan(ctx);
        if (message) announceStatus(ctx.feedback, message);
      } catch (error) {
        if (current()) throw error;
      }
    },
  };
  life.signal.addEventListener("abort", () => ctx.sizing?.disconnect(), {once: true});

  ctx.shareControls = createShareControls(ui, {
    view, feedback, liveStatus, shareManual,
    getShareHash: () => offplanHash(ctx.state, ctx.selected),
    onTogglePresent: () => {},
  });
  ctx.layerController = createLayerController({
    ui, view, stage, plan: {tree: []}, layers, cursorLabel: uiText("Сегодня"),
    projectView: true, defaultGrouping: "none",
    getMode: () => ctx.state.mode, getGrouping: () => "none", setGrouping: () => {},
    getDock: () => ctx.inspectorDock, setDock: d => { ctx.inspectorDock = d; },
    getSelected: () => ctx.selected,
    getTitleColWidth: () => ctx.titleColWidth,
    isGroupSelection: () => false, hasVisibleSelection: () => Boolean(ctx.selected),
    isDialogOpen: editorDialogOpen,
    onUpdateChart: action => { action(); redrawOffplan(ctx); },
    onDeselect: () => chooseSelection(ctx, null),
    onFitTicks: () => ctx.fitTickLabels(),
    onDrawLinks: () => {},
    onMarkSelection: () => markOffplanSelection(stage, ctx.selected),
  });

  view.classList.add("gantt-workspace");
  stage.style.setProperty("--gantt-title-col", ctx.titleColWidth + "%");
  view.classList.toggle("gantt-layout-side", ctx.inspectorDock === "side");
  view.replaceChildren(stage, detailPlace, feedback, liveStatus, shareManual);
  stage.replaceChildren(node("p", "gantt-context", uiText("Загрузка…")));
  setupOffplanListeners(ctx, life);

  try {
    await ctx.load(true);
  } catch (error) {
    if (view.isConnected) view.replaceChildren(notice(error.message));
  }
}
