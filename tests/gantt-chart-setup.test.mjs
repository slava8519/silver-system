import assert from "node:assert/strict";
import test from "node:test";

import {createMemoryStorage, installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {
  addInitiativeForChart,
  createChartStage,
  createChartState,
  createLayerController,
  readInspectorDock,
  scheduleMidnight,
  setupLifecycleObservers,
  writeInspectorDock,
} from "../second_brain/web/gantt/gantt-chart-setup.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("gantt-chart-setup manages dock storage, layer controller popover safety, stage/state setup, and lifecycle", async () => {
  const storage = createMemoryStorage();
  const {doc, win, flushMutations, cleanup} = installDOM({
    initialHref: "http://127.0.0.1:8765/#plan/pl1?row=group%2Fdirection%2Fd1",
    storage,
    trackTimers: true,
  });
  try {
    assert.equal(readInspectorDock("side"), "side");
    writeInspectorDock("bottom");
    assert.equal(readInspectorDock("side"), "bottom");

    const ui = makeUI(doc, {
      api: async url => {
        if (url === "plan/okr-options?projectsOnly=1") {
          return {projects: [{id: "proj-1", title: "Проект 1"}]};
        }
        return {};
      },
    });
    const view = doc.createElement("div");
    doc.body.append(view);
    const nodes = createChartStage(ui.node);
    view.append(nodes.stage, nodes.detailPlace, nodes.feedback, nodes.liveStatus, nodes.shareManual);

    let disposed = false;
    const plan = {
      id: "pl1",
      title: "План Q4",
      status: "open",
      objectives: [{id: "o1", title: "Цель", results: [{id: "r1", title: "КР 1", taskIds: []}]}],
      items: [{id: "t1", title: "Задача"}],
    };
    const ctx = createChartState({
      ui,
      view,
      id: "pl1",
      planId: "pl1",
      projectView: false,
      source: "plan?id=pl1",
      vault: "Vault",
      root: "/vault",
      layers: new Set(["due", "now", "range"]),
      dispose: () => { disposed = true; },
      initial: plan,
      selectedId: null,
      query: new URLSearchParams("row=group%2Fdirection%2Fd1"),
      clock: {closed: false, archive: null, today: 20790, hasStatusDay: true, cursorLabel: "Сегодня"},
      okrLayout: true,
      nodes,
      hasSelection: (_plan, key) => key === "group/direction/d1",
      drawLinks: () => {},
    });
    assert.equal(ctx.grouping, "direction");
    assert.equal(ctx.inspectorDock, "bottom");

    let markCount = 0;
    const layerController = createLayerController({
      ui,
      view,
      stage: nodes.stage,
      plan,
      layers: ctx.layers,
      cursorLabel: ctx.cursorLabel,
      projectView: false,
      defaultGrouping: "tree",
      getMode: () => ctx.mode,
      getGrouping: () => ctx.grouping,
      setGrouping: g => { ctx.grouping = g; },
      getDock: () => ctx.inspectorDock,
      setDock: d => { ctx.inspectorDock = d; },
      getSelected: () => ctx.selected,
      getTitleColWidth: () => ctx.titleColWidth,
      isGroupSelection: () => false,
      hasVisibleSelection: () => false,
      isDialogOpen: editorDialogOpen,
      onUpdateChart: fn => fn(),
      onDeselect: () => {},
      onFitTicks: () => {},
      onDrawLinks: () => {},
      onMarkSelection: () => { markCount += 1; },
    });
    ctx.layerController = layerController;

    // Simulate legacy environment where :popover-open throws SyntaxError
    const origMatches = layerController.layerPanel.matches.bind(layerController.layerPanel);
    layerController.layerPanel.matches = selector => {
      if (selector === ":popover-open") throw new DOMException("Unsupported", "SyntaxError");
      return origMatches(selector);
    };
    const toolbar = doc.createElement("div");
    toolbar.className = "gantt-toolbar";
    toolbar.append(layerController.layerButton, layerController.layerPanel);
    nodes.stage.append(toolbar);
    layerController.arrangePicker();
    layerController.applyLayers();
    assert.equal(markCount, 1);

    let jumped = 0;
    let cleared = 0;
    const life = new AbortController();
    setupLifecycleObservers(ctx, life, {
      refreshChartData: async () => {},
      setPresentingMode: () => {},
      chooseSelection: (_c, next) => { if (next === null) cleared += 1; },
      jumpToToday: () => { jumped += 1; },
      reportError: () => {},
    });

    win.dispatchEvent({type: "keydown", key: "t", code: "KeyT", preventDefault() {}});
    assert.equal(jumped, 1);
    win.dispatchEvent({type: "keydown", key: "Escape", preventDefault() {}});
    assert.equal(cleared, 1);

    const trigger = ui.button("Добавить инициативу");
    view.append(trigger);
    await addInitiativeForChart(ctx, trigger, "r1", {
      refreshAfterEdit: async () => {},
      setSelected: () => {},
      reportError: () => {},
    });
    assert.equal(editorDialogOpen(), true);
    leaveEditor(() => {});

    scheduleMidnight(ctx, life, () => {});
    view.remove();
    flushMutations();
    assert.equal(disposed, true);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});
