import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {dayOf, futureReportStart, planQuarter} from "../second_brain/web/gantt/gantt-axis.js";
import {chartRows} from "../second_brain/web/gantt/gantt-tree.js";
import {renderGanttBoard} from "../second_brain/web/gantt/gantt-board.js";
import {buildGanttToolbar, createGanttIntro} from "../second_brain/web/gantt/gantt-toolbar.js";
import {ganttHash, renderPresentSummary} from "../second_brain/web/gantt/gantt-present.js";
import {rowInspector} from "../second_brain/web/gantt/gantt-detail-panel.js";
import {draftToggleControl, membershipButton} from "../second_brain/web/gantt/gantt-scope.js";

test("planQuarter and chartRows sort KRs inside objectives by krKind band and planOrder.resultOrder even without index", () => {
  const plan = {
    id: "q1-2027", title: "Q1 2027", period: "2027-Q1",
    planOrder: {objectiveOrder: ["o1"], resultOrder: {o1: ["kr-dl-2", "kr-mm", "kr-dl-1", "kr-qm"]}},
    items: [{id: "t1", title: "Task 1", objectiveId: "o1", keyResultId: "kr-mm"}],
    tree: [
      {key: "objective/o1", kind: "objective", id: "o1", title: "Goal 1", parentKey: null, level: 0},
      {key: "result/kr-dl-1", kind: "result", id: "kr-dl-1", title: "Deadline 1", parentKey: "objective/o1", level: 1},
      {key: "result/kr-dl-2", kind: "result", id: "kr-dl-2", title: "Deadline 2", parentKey: "objective/o1", level: 1},
      {key: "result/kr-qm", kind: "result", id: "kr-qm", title: "Quarterly", parentKey: "objective/o1", level: 1},
      {key: "result/kr-mm", kind: "result", id: "kr-mm", title: "Monthly", parentKey: "objective/o1", level: 1},
    ],
    objectives: [{
      id: "o1", title: "Goal 1",
      results: [
        {id: "kr-dl-1", objectiveId: "o1", title: "Deadline 1", krKind: "deadline", taskIds: []},
        {id: "kr-dl-2", objectiveId: "o1", title: "Deadline 2", krKind: "deadline", taskIds: []},
        {id: "kr-qm", objectiveId: "o1", title: "Quarterly", krKind: "quarterly_metric", taskIds: []},
        {id: "kr-mm", objectiveId: "o1", title: "Monthly", krKind: "monthly_metric", taskIds: ["t1"]},
      ],
    }],
  };
  const q = planQuarter(plan);
  assert.ok(q && q.zoom === "quarter" && q.size === 90);
  assert.equal(futureReportStart(plan, dayOf("2026-12-01")), "2027-01-01");

  const rows = chartRows(plan, "", new Set(), {enabled: false, hidden: new Set()});
  const ids = rows.filter(r => r.kind === "result").map(r => r.id);
  assert.deepEqual(ids, ["kr-mm", "kr-qm", "kr-dl-2", "kr-dl-1"]);
});

test("gantt-board renders 8-col Type column, metric Gantt tracks, goal entry.readiness, and draftShowMode masks", t => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/q1?tab=list&draft=1"});
  t.after(cleanup);
  const ui = makeUI(doc);
  const period = {start: 20819, size: 90, months: ["2027-01", "2027-02", "2027-03"], zoom: "quarter"};
  const plan = {
    id: "q1", title: "Q1 2027", period: "2027-Q1", status: "draft",
    planOrder: {objectiveOrder: ["o1"], resultOrder: ["kr1", "kr2"]},
    items: [{id: "t1", title: "Work 1", parentId: null, objectiveId: "o1", keyResultId: "kr1", start: "2027-01-05", due: "2027-01-20", readiness: {value: 50}}],
    tree: [
      {key: "objective/o1", kind: "objective", id: "o1", title: "Goal 1", parentKey: null, level: 0, value: 35, readiness: 35, workReadiness: 10, basis: "delivery"},
      {key: "result/kr1", kind: "result", id: "kr1", title: "Metric KR", parentKey: "objective/o1", level: 1, value: 80},
      {key: "result/kr2", kind: "result", id: "kr2", title: "Quarterly KR", parentKey: "objective/o1", level: 1, value: 50},
    ],
    objectives: [{
      id: "o1", title: "Goal 1", readiness: 35, workReadiness: 10, readinessBasis: "delivery",
      results: [
        {id: "kr1", objectiveId: "o1", title: "Metric KR", krKind: "monthly_metric", readiness: 80, taskIds: ["t1"],
          metrics: [{id: "m1", title: "SLA", period: "month", target: 99, operator: ">=", unit: "%",
            monthValues: {"2027-01": {value: 99, met: true}, "2027-02": null, "2027-03": null}}]},
        {id: "kr2", objectiveId: "o1", title: "Quarterly KR", krKind: "quarterly_metric", readiness: 50, taskIds: [],
          outcome: {mode: "metric", dueQuarter: "2027-Q1"}, metrics: [{id: "m2", title: "Launch", kind: "boolean", target: true}]},
      ],
    }],
  };
  const rows = chartRows(plan, "", new Set(), {enabled: false, hidden: new Set()});
  const base = {
    ui, rows, scopeRows: plan.items, plan, period, today: 20830, hasStatusDay: true, cursorLabel: "Сегодня",
    grouping: "tree", okrLayout: true, rootKey: "plan/q1", selected: null, open: {},
    sizing: {disconnect: () => {}, observe: () => {}}, setFitTickLabels: () => {},
    getTitleColWidth: () => 50, setTitleColWidth: () => {}, onFitTicks: () => {}, onDrawLinks: () => {},
    stage: doc.createElement("div"), folded: new Set(), isOpen: () => true,
    onToggle: () => {}, onSelect: () => {}, onDrag: () => {},
    planMonths: ["2027-01", "2027-02", "2027-03"],
  };

  // Active mode
  const activeBoard = renderGanttBoard({...base, mode: "chart", canEdit: true, draftShowMode: false});
  assert.ok(activeBoard.board.querySelector(".gantt-goal-progress"));
  assert.match(activeBoard.board.querySelector(".gantt-goal-band").textAll(), /35%/);
  assert.ok(activeBoard.board.querySelector(".gantt-metric-segment"));

  // List mode 8 columns
  const listBoard = renderGanttBoard({...base, mode: "list", canEdit: false, draftShowMode: false});
  assert.equal(listBoard.board.querySelectorAll("thead th").length, 8);

  // draftShowMode hides goal %, omits fill bars, replaces % with Запланировано/—
  const draftBoard = renderGanttBoard({...base, mode: "chart", canEdit: true, draftShowMode: true});
  assert.equal(draftBoard.board.querySelector(".gantt-goal-progress"), null);
  assert.equal(draftBoard.board.querySelector(".gantt-fill"), null);
});

test("gantt-toolbar, gantt-present, rowInspector, and gantt-scope wire draftShowMode, krKind filter, and draft plans", async t => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/q1?tab=gantt&draft=1"});
  t.after(cleanup);
  const ui = makeUI(doc, {
    api: async ep => ep === "plans" ? {items: [{id: "q2", title: "Q2 Draft", status: "draft"}]} : {},
    go: () => {},
  });
  const plan = {
    id: "q1", title: "Q1 2027", period: "2027-Q1", status: "draft", revision: "r1",
    objectives: [{id: "o1", title: "Goal 1", results: [{id: "kr1", title: "KR 1", taskIds: ["t1"]}]}],
    tree: [], items: [{id: "t1", title: "Task 1", readiness: {value: 45}}],
  };

  assert.match(ganttHash({id: "q1", tab: "gantt", draft: "1", krKind: "deadline"}), /draft=1/);
  assert.match(ganttHash({id: "q1", tab: "gantt", draft: "1", krKind: "deadline"}), /krKind=deadline/);

  const total = doc.createElement("span");
  const presentKpi = doc.createElement("div");
  renderPresentSummary(ui, {plan, scopeRows: plan.items, statusDay: 20830, total, presentKpi, draftShowMode: true});
  assert.ok(presentKpi.querySelector(".kr-draft-badge"));
  assert.equal(total.hidden, true);

  const draftButton = draftToggleControl({ui, data: plan, draftShowMode: true, onToggle: () => {}});
  const intro = createGanttIntro({
    ui, plan, catalog: {items: [plan]}, id: "q1", planId: "q1", vault: "v", root: "/vault",
    projectView: false, closed: false, query: new URLSearchParams("draft=1"),
    getPresenting: () => false, getSelected: () => null, isDialogOpen: () => false,
    onRefresh: () => {}, onRefreshAfterEdit: () => {}, onRenderProjectFacts: () => {},
    onRenderCycleLinks: () => {},
    presentControls: {
      draftButton,
      copyLinkButton: doc.createElement("button"),
      printButton: doc.createElement("button"),
      presentButton: doc.createElement("button"),
    },
    okrLink: (u, p) => u.link("OKR", "#okr?plan=" + p),
    urlFor: id => "#plan/" + id,
    chartURL: s => "#plan/q1" + (s ? "?task=" + s : ""),
    getPlan: () => plan,
  });
  assert.ok(intro.intro.querySelector('.gantt-head-actions [data-control="draft-mode"]'));

  let krKind = "";
  let addKrCount = 0;
  const layerButton = doc.createElement("button");
  const layerPanel = doc.createElement("div");
  const toolbar = buildGanttToolbar({
    ui, plan, projectView: false, closed: false, mode: "chart", setMode: () => {}, grouping: "okr",
    inspectorDock: "right",
    layerController: {
      layerButton, layerPanel,
      syncPicker: () => {}, isDisplayCustomized: () => false, arrangePicker: () => {},
    },
    isBusy: () => false, presenting: false, isDialogOpen: () => false,
    onUpdateChart: fn => fn(), onSetSelected: () => {}, onRefreshAfterEdit: () => {},
    getScope: () => "", setScope: () => {}, folded: new Set(), getSelected: () => null,
    isGroupSelection: () => false, hasVisibleSelection: () => false, onChoose: () => {}, onDrawInspector: () => {},
    chartURL: () => "#plan/q1",
    getKrKind: () => krKind, setKrKind: v => { krKind = v; },
    onAddKeyResult: () => { addKrCount += 1; },
    period: {start: 20819, size: 90, zoom: "quarter"}, setPeriod: () => {}, fit: {start: 20819, size: 90},
    today: 20830, archive: null, cursorLabel: "Сегодня",
  });
  const filterSel = toolbar.controls.querySelector('select[data-control="kr-kind"]');
  assert.ok(filterSel);
  filterSel.value = "monthly_metric";
  filterSel.dispatch("change");
  assert.equal(krKind, "monthly_metric");

  const addSelect = toolbar.controls.querySelector("select.gantt-create-select");
  assert.ok(addSelect);
  addSelect.value = "key_result";
  addSelect.dispatch("change");
  assert.equal(addKrCount, 1);

  // rowInspector hides readiness editing in draftShowMode
  const inspector = rowInspector(ui, {
    task: {
      id: "t1", title: "Task 1", readiness: {value: 45, kind: "fact"}, latest: [], latestTotal: 0,
      relations: {predecessors: [], successors: []},
    },
    row: {id: "t1", title: "Task 1"},
    root: "/vault",
    draftShowMode: true,
    draftParam: "1",
    plan,
    deselect: () => {},
  });
  assert.equal(inspector.element.querySelector("button[data-action='edit-readiness']"), null);
  assert.match(inspector.element.textAll(), /Запланировано/);

  // membershipButton opens modal that keeps draft plans available for move
  const mBtn = membershipButton(ui, plan, {id: "t1", title: "Task 1"}, () => {});
  assert.ok(mBtn);
  doc.body.append(mBtn);
  mBtn.click();
  const actionSel = doc.body.querySelector('dialog.editor-dialog select[name="action"]');
  assert.ok(actionSel);
  actionSel.value = "move";
  actionSel.dispatch("change");
  await new Promise(r => setTimeout(r, 10));
  assert.match(doc.body.querySelector("dialog.editor-dialog").textAll(), /Q2 Draft/);
});
