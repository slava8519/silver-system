import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {
  acceptsMetric,
  outcomeOwner,
  renderOutcomeRow,
  renderResultOutcome,
} from "../second_brain/web/gantt/gantt-outcome-row.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("gantt-outcome-row renders result outcomes, objective banners, and acceptsMetric", () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/p1"});
  try {
    const ui = makeUI(doc);
    const plan = {
      id: "p1",
      status: "open",
      objectives: [
        {
          id: "o1",
          title: "Цель 1",
          outcome: {mode: "deadline", start: "2026-12-01", due: "2026-12-20"},
          results: [
            {
              id: "r1",
              title: "КР 1.1",
              outcome: {mode: "deadline", due: "2026-12-15"},
            },
            {
              id: "r2",
              title: "КР 1.2",
              outcome: {mode: "metric"},
            },
          ],
        },
      ],
      tree: [{key: "result/r1", kind: "result", id: "r1"}],
      items: [],
    };

    assert.equal(acceptsMetric(plan, "result/r1"), false);
    assert.equal(acceptsMetric(plan, "result/r2"), true);
    assert.equal(outcomeOwner(plan, "objective/o1").id, "o1");

    const ctx = {
      ui,
      plan,
      mode: "chart",
      closed: false,
      presenting: false,
      period: {start: 20780, size: 35},
      statusDay: 20795,
      isBusy: () => false,
      onRefreshAfterEdit: async () => {},
    };

    const laneContainer = doc.createElement("div");
    renderResultOutcome(ctx, "result/r1", "КР 1.1", laneContainer, {done: 1, total: 2});
    assert.ok(laneContainer.classList.contains("gantt-result-dated"));
    const resultBtn = laneContainer.querySelector("button.gantt-outcome");
    assert.ok(resultBtn);
    assert.equal(resultBtn.getAttribute("aria-haspopup"), "dialog");

    const listRow = doc.createElement("tr");
    renderResultOutcome({...ctx, mode: "list"}, "result/r1", "КР 1.1", listRow, null);
    assert.ok(listRow.children.length >= 2);
    assert.ok(listRow.querySelector("button.gantt-outcome"));

    const tableBody = doc.createElement("tbody");
    const isDeadlineObj = renderOutcomeRow(
      ctx,
      "objective/o1",
      tableBody,
      "Цель 1",
      () => doc.createElement("div"),
      {done: 1, total: 2},
    );
    assert.equal(isDeadlineObj, true);
    assert.equal(tableBody.children.length, 1);
    assert.equal(tableBody.children[0].dataset.owner, "objective/o1");
    assert.ok(tableBody.children[0].querySelector(".outcome-track"));

    // Clicking the outcome button opens the outcome dialog
    resultBtn.click();
    assert.equal(editorDialogOpen(), true);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});
