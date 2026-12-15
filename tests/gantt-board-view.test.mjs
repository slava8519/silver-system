import assert from "node:assert/strict";
import test from "node:test";

import {createMemoryStorage, installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {
  buildTimelineLane,
  renderGanttBoard,
  renderTimeAxisHeader,
  revealTaskInTree,
} from "../second_brain/web/gantt/gantt-board.js";
import {
  buildGanttLegend,
  drawLinks,
  markSelection,
} from "../second_brain/web/gantt/gantt-links.js";
import {
  buildGanttToolbar,
  createGanttIntro,
  createLayerController,
  readInspectorDock,
  resolvePlanClock,
  writeInspectorDock,
} from "../second_brain/web/gantt/gantt-toolbar.js";
import {
  drawInspector,
  endpoint,
  hasSelection,
  journalFor,
  readDetail,
  renderCycleLinks,
  renderProjectContextFacts,
} from "../second_brain/web/gantt/gantt-inspector-host.js";
import {openGanttChart} from "../second_brain/web/gantt/gantt-view.js";
import {
  DEFAULT_TITLE_COL_WIDTH,
  announceStatus,
  attachColResizer,
  readTitleColWidth,
  urlFor,
  writeTitleColWidth,
} from "../second_brain/web/gantt/gantt-present.js";
import {editorDialogOpen, leaveEditor, openEditorDialog} from "../second_brain/web/shared/editor-dialog.js";

test("gantt-present directly handles title col width, urlFor, announceStatus, and attachColResizer keyboard/dblclick", () => {
  const storage = createMemoryStorage();
  const {doc, cleanup} = installDOM({storage});
  try {
    assert.equal(readTitleColWidth(), DEFAULT_TITLE_COL_WIDTH);
    writeTitleColWidth(52);
    assert.equal(readTitleColWidth(), 52);
    assert.equal(urlFor("pl1", "t1", "kr1"), "#plan/pl1?task=t1&okr=kr1");

    const ui = makeUI(doc);
    const fb = ui.node("div", "sr-only");
    fb.setAttribute("role", "status");
    doc.body.append(fb);
    announceStatus(fb, "Готово", true);
    assert.equal(doc.body.querySelector('[role="status"].sr-only').textContent, "Готово");
    assert.ok(doc.body.querySelector(".toast-item"));

    let colW = 43, fits = 0, draws = 0;
    const stage = ui.node("div");
    const workHead = ui.node("th");
    const table = ui.node("table");
    attachColResizer({
      ui, stage,
      getTitleColWidth: () => colW,
      setTitleColWidth: v => { colW = v; },
      onFitTicks: () => { fits += 1; },
      onDrawLinks: () => { draws += 1; },
    }, workHead, table);
    const resizer = workHead.querySelector('[role="separator"]');
    resizer.dispatch("keydown", {key: "ArrowRight"});
    assert.equal(colW, 46);
    resizer.dispatch("keydown", {key: "ArrowLeft"});
    assert.equal(colW, 43);
    resizer.dispatch("keydown", {key: "Home"});
    assert.equal(colW, DEFAULT_TITLE_COL_WIDTH);
    resizer.dispatch("dblclick");
    assert.equal(fits >= 4 && draws >= 4, true);
  } finally {
    cleanup();
  }
});

test("gantt-board, gantt-links, and gantt-toolbar render chart/list, SVG links, legend, and toolbar controls", () => {
  const storage = createMemoryStorage();
  const {doc, cleanup} = installDOM({storage, initialHref: "http://127.0.0.1:8765/#plan/pl1"});
  try {
    const ui = makeUI(doc, {go: () => {}});
    assert.equal(readInspectorDock(), "side");
    writeInspectorDock("bottom");
    assert.equal(readInspectorDock(), "bottom");

    const clock = resolvePlanClock({status: "closed", closedAt: "2026-11-30T12:00:00Z"}, false, () => 20000);
    assert.equal(clock.closed, true);

    const plan = {
      id: "pl1", title: "Q4", scope: "plan",
      project: {due: "2026-12-20", projectStart: "2026-11-01"},
      objectives: [{id: "o1", title: "Goal 1", results: [{id: "kr1", title: "KR 1", taskIds: ["t1"]}]}],
      tree: [{key: "objective/o1", kind: "objective", title: "Goal 1", level: 0, expandable: true}],
      items: [
        {id: "t1", title: "Task 1", start: "2026-12-01", due: "2026-12-10", forecast: "2026-12-12", readiness: {value: 50, kind: "estimate"}, direction: "d1", directionTitle: "ИТ"},
        {id: "t2", title: "Milestone 1", kind: "milestone", due: "2026-12-15", completed: "2026-12-14", direction: "d1", directionTitle: "ИТ"},
      ],
    };
    const folded = new Set(["direction/d1"]);
    assert.equal(revealTaskInTree(plan, "", folded, "plan/pl1", "direction", "t1"), true);
    assert.equal(folded.has("direction/d1"), false);

    const stage = ui.node("section");
    const axis = ui.node("th");
    const table = ui.node("table");
    const fitTicks = renderTimeAxisHeader(ui, {
      axis, table, period: {start: 20780, size: 30}, today: 20790, cursorLabel: "Сегодня", cursorVisible: true,
      projectView: true, project: plan.project,
    });
    fitTicks();
    assert.ok(table.style["--gantt-grid-lines"].includes("linear-gradient"));

    const lane = buildTimelineLane(ui, {period: {start: 20780, size: 30}, today: 20790, cursorLabel: "Сегодня", cursorVisible: true, projectDue: "2026-12-20"});
    assert.ok(lane.querySelector(".gantt-now"));

    let chosen = null;
    const boardRes = renderGanttBoard({
      ui, stage, plan, projectView: false, mode: "chart", grouping: "direction", scope: "",
      scopeRows: plan.items, folded: new Set(), rootKey: "plan/pl1",
      period: {start: 20780, size: 30}, today: 20790, hasStatusDay: true, cursorLabel: "Сегодня",
      closed: false, presenting: false, sizing: {disconnect() {}, observe() {}},
      getTitleColWidth: () => 43, setTitleColWidth: () => {}, setFitTickLabels: () => {},
      onFitTicks: () => {}, onDrawLinks: () => {}, onRedraw: () => {},
      onChoose: id => { chosen = id; }, onActivateRow: () => {},
      isBusy: () => false, bumpRefreshVersion: () => {}, setDragging: () => {}, onUpdateCalendarDay: () => {},
    });
    stage.append(boardRes.board);
    doc.body.append(stage);

    // SVG dependency links + selection markers + legend
    const layers = new Set(["relations", "range", "due", "forecast", "completed", "now", "legend", "notes"]);
    markSelection(ui, stage, {
      selected: "t1", mode: "chart", layers,
      detail: {relations: {predecessors: [{id: "t2"}], successors: []}},
    });
    const svg = stage.querySelector("svg");
    assert.ok(svg);
    assert.equal(svg.namespaceURI, "http://www.w3.org/2000/svg");
    assert.ok(svg.querySelector("path"));
    drawLinks(stage, {layers: new Set(), detail: null, selected: "t1"});
    assert.equal(stage.querySelector("svg"), null);

    const legend = buildGanttLegend(ui, boardRes.body, {mode: "chart", cursorVisible: true, cursorLabel: "Сегодня", today: 20790, projectDue: "2026-12-20"});
    assert.ok(legend.querySelectorAll(".gantt-legend-item").length >= 3);

    // Keyboard ArrowDown inside board triggers onChoose
    const firstCtrl = boardRes.body.querySelector("[data-selection]");
    firstCtrl.dispatch("keydown", {key: "ArrowDown"});
    assert.ok(chosen);

    // Layer controller + toolbar + intro
    let mode = "chart", grouping = "direction", scope = "unknown-scope", dock = "side";
    const lc = createLayerController({
      ui, view: doc.body, stage, plan, layers, cursorLabel: "Сегодня", projectView: false, defaultGrouping: "direction",
      getMode: () => mode, getGrouping: () => grouping, setGrouping: g => { grouping = g; },
      getDock: () => dock, setDock: d => { dock = d; }, getSelected: () => null, getTitleColWidth: () => 43,
      isGroupSelection: () => false, hasVisibleSelection: () => false, isDialogOpen: () => false,
      onUpdateChart: fn => fn(), onDeselect: () => {}, onFitTicks: () => {}, onDrawLinks: () => {}, onMarkSelection: () => {},
    });
    const {controls} = buildGanttToolbar({
      ui, plan, projectView: false, closed: false, mode, setMode: m => { mode = m; },
      grouping, inspectorDock: dock, layerController: lc, isBusy: () => false, presenting: false,
      isDialogOpen: () => false, getScope: () => scope, setScope: s => { scope = s; }, getScopeRows: () => plan.items,
      folded: new Set(), getSelected: () => null, isGroupSelection: () => false, hasVisibleSelection: () => false,
      period: {start: 20780, size: 30}, setPeriod: () => {}, fit: () => ({start: 20780, size: 30}),
      today: 20790, archive: null, cursorLabel: "Сегодня", chartURL: () => "#plan/pl1",
      onUpdateChart: fn => fn(), onChoose: () => {}, onDrawInspector: () => {}, onSetSelected: () => {}, onRefreshAfterEdit: async () => {},
    });
    assert.equal(scope, ""); // unknown scope reset via selectedIndex < 0
    assert.ok(controls.querySelector(".gantt-mode-switch"));

    const intro = createGanttIntro({
      ui, plan, catalog: {items: [{id: "pl1", title: "Q4"}]}, id: "pl1", planId: "pl1", vault: "V", root: "/v",
      projectView: false, closed: false, query: new URLSearchParams(),
      getPlan: () => plan, getPresenting: () => false, getSelected: () => null, isDialogOpen: () => false,
      onRefresh: () => {}, onRefreshAfterEdit: async () => {}, onRenderProjectFacts: () => {}, onRenderCycleLinks: () => {},
      presentControls: {copyLinkButton: ui.button("C"), printButton: ui.button("P"), presentButton: ui.button("S")},
      okrLink: () => ui.link("OKR", "#okr"), urlFor, chartURL: () => "#plan/pl1",
    });
    assert.ok(intro.intro.querySelector(".gantt-plan-chooser"));
  } finally {
    cleanup();
  }
});

test("gantt-inspector-host and openGanttChart handle selection, inspector rendering, Esc/T shortcuts, and disposal", async () => {
  const storage = createMemoryStorage();
  const {doc, win, loc, flushMutations, cleanup} = installDOM({
    initialHref: "http://127.0.0.1:8765/#plan/pl1?row=t1",
    storage,
    trackTimers: true,
  });
  try {
    const planPayload = {
      id: "pl1", title: "План Q4", scope: "plan", status: "open", revision: "pr-1",
      name: "V", root: "/vault",
      items: [{id: "t1", title: "Задача 1", direction: "d1", directionTitle: "ИТ", due: "2026-12-10", revision: "tr-1"},
        {id: "t2", title: "Задача 2", direction: "d1", directionTitle: "ИТ", due: "2026-12-11", revision: "tr-2"}],
      objectives: [],
      tree: [],
    };
    let finishSelection;
    const api = async url => {
      if (url === "plans") return {name: "V", root: "/vault", items: [{id: "pl1", title: "План Q4"}]};
      if (url.startsWith("plan?id=")) return planPayload;
      if (url === "plan/task?id=t2") {
        await new Promise(resolve => { finishSelection = resolve; });
        return {...planPayload.items[1], brief: {text: "", sources: []}, latest: [], latestTotal: 0};
      }
      if (url.startsWith("plan/task?id=")) return {...planPayload.items[0], brief: {text: "Кратко", sources: []}, latest: [], latestTotal: 0};
      if (url.startsWith("plan/dependencies?id=")) return {predecessors: [], successors: []};
      return {};
    };
    const ui = makeUI(doc, {api, go: () => {}});

    assert.equal(endpoint("plan", "a/b"), "plan?id=a%2Fb");
    assert.equal(hasSelection(planPayload, "t1", false), true);
    assert.equal(hasSelection(planPayload, "group/direction/d1", false), true);
    const j = journalFor(api, "pl1", {kind: "group", id: "g1"});
    assert.equal(typeof j.workEvents, "function");

    const det = await readDetail(api, {id: "t1", data: planPayload, projectView: false, closed: false, planId: "pl1"});
    assert.equal(det.id, "t1");

    const pf = doc.createElement("p"), pu = doc.createElement("details");
    renderProjectContextFacts(ui, {
      plan: {project: {status: "active", due: "2026-12-20", projectUpdates: {brief: {text: "S"}, events: [], total: 0}}},
      id: "pr1", vault: "V", projectFacts: pf, projectUpdates: pu,
    });
    assert.equal(pf.hidden, false);
    assert.equal(pu.hidden, false);

    const cd = doc.createElement("time"), cs = doc.createElement("div");
    renderCycleLinks(ui, {
      plan: {path: "Plans/Q3.md", closedAt: "2026-10-01T10:00:00Z", weeklyReviews: [{title: "W1", path: "R/1.md"}], weeklyReviewError: "err"},
      root: "/vault", archive: null, cycleDate: cd, cycleStatus: cs,
    }, s => s);
    assert.ok(cs.textAll().includes("err"));

    // Full openGanttChart mount + Esc deselect + T jump + disposal on detach
    const view = doc.createElement("div");
    doc.body.append(view);
    let disposed = null;
    await openGanttChart(ui, view, "pl1", null, "plan", new Set(["due", "now", "range", "legend"]), {
      okrLink: () => ui.link("OKR", "#okr"),
      setDispose: fn => { disposed = fn; },
    });
    assert.ok(view.querySelector(".gantt-inspector"));
    assert.equal(view.classList.contains("has-detail"), true);

    // A delayed second row must not replace the first row underneath its editor.
    const initialHash = loc.hash;
    view.querySelector('[data-selection="t2"]').click();
    const session = openEditorDialog({title: "Уточнить", content: ui.node("form")});
    finishSelection();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(loc.hash, initialHash);
    session.close();

    // Direct drawInspector for overview fold
    const dp = doc.createElement("div");
    drawInspector({
      ui, view, detailPlace: dp, plan: planPayload, selected: null, detail: null, closed: false, presenting: false,
      root: "/vault", urlFor, choose: () => {}, refreshAfterEdit: async () => {}, setInspector: () => {},
      scopeRows: planPayload.items, scope: "", projectView: false, archive: null, today: 20790,
      overviewOpen: false, setOverviewOpen: () => {},
    });
    assert.ok(dp.querySelector(".gantt-overview-fold"));

    // Keyboard T jumps to today, Esc clears selection
    win.dispatchEvent({type: "keydown", key: "t", code: "KeyT", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }});
    assert.ok(view.querySelector('select[data-control="window"]').value !== "fit");

    const zoom = view.querySelector('select[data-control="window"]');
    zoom.value = "quarter";
    zoom.dispatch("change");
    const months = () => [...view.querySelectorAll(".gantt-axis-month")].map(cell => cell.title);
    const currentQuarter = months();
    assert.equal(currentQuarter.length, 3);
    view.querySelector('[data-control="next"]').click();
    assert.notDeepEqual(months(), currentQuarter);
    win.dispatchEvent({type: "keydown", key: "t", code: "KeyT", preventDefault() {}});
    assert.deepEqual(months(), currentQuarter);
    assert.equal(view.querySelector('select[data-control="window"]').value, "quarter");

    win.dispatchEvent({type: "keydown", key: "Escape", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }});
    await new Promise(r => setTimeout(r, 10));
    assert.equal(loc.hash, "#plan/pl1");

    // MutationObserver aborts lifecycle when detached
    view.remove();
    flushMutations();
    disposed?.();
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});
