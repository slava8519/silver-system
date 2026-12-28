import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {
  acceptsMetric,
  deliveryLine,
  outcomeOwner,
  renderOutcomeRow,
  renderResultOutcome,
} from "../second_brain/web/gantt/gantt-outcome-row.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("gantt-outcome-row renders result outcomes, objective banners, deliveryLine, and acceptsMetric", () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/p1"});
  try {
    const ui = makeUI(doc);
    const plan = {
      id: "p1",
      status: "open",
      decisions: [
        {objectiveId: "o1", kind: "replan", resultTitle: "КР 1.1", reason: "Уточнили срок"},
      ],
      objectives: [
        {
          id: "o1",
          title: "Цель 1",
          outcome: {mode: "deadline", start: "2026-12-01", due: "2026-12-20"},
          results: [
            {
              id: "r1",
              title: "КР 1.1",
              planned: true,
              outcome: {mode: "deadline", due: "2026-12-15", dueMonth: "2026-12", proposedMonth: "2027-01", proposalReason: "Перенос"},
            },
            {
              id: "r2",
              title: "КР 1.2",
              outcome: {mode: "metric"},
            },
            {
              id: "r3",
              title: "КР 1.3",
              outcome: {mode: "deadline", proposedMonth: "2026-12"},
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

    const objLead = doc.createElement("div");
    deliveryLine(ctx, "objective/o1", "Цель 1", objLead);
    assert.ok(objLead.querySelector(".delivery-composition"));

    const resLead = doc.createElement("div");
    deliveryLine(ctx, "result/r1", "КР 1.1", resLead);
    assert.ok(resLead.querySelector(".delivery-neutral"));
    assert.ok(resLead.querySelector(".delivery-month.is-proposed"));

    const laneContainer = doc.createElement("div");
    renderResultOutcome(ctx, "result/r1", "КР 1.1", laneContainer, {done: 1, total: 2});
    assert.ok(laneContainer.classList.contains("gantt-result-dated"));

    const metricLead = doc.createElement("div");
    const metricLane = doc.createElement("div");
    const metric = outcomeOwner(plan, "result/r2").outcome;
    Object.assign(metric, {previousDue: "2026-12-15", dueQuarter: "2027-Q1"});
    renderResultOutcome(ctx, "result/r2", "КР 1.2", metricLane, null, metricLead);
    assert.match(metricLead.querySelector("button.gantt-outcome").textContent, /15\.12\.2026 → I квартал 2027/);
    assert.equal(metricLane.children.length, 0);

    const monthLane = doc.createElement("div");
    renderResultOutcome(ctx, "result/r3", "КР 1.3", monthLane, {done: 0, total: 1});
    assert.ok(monthLane.querySelector(".delivery-window.is-proposed"));

    const listRow = doc.createElement("tr");
    renderResultOutcome({...ctx, mode: "list"}, "result/r1", "КР 1.1", listRow, null);
    assert.ok(listRow.children.length >= 2);
    const resultBtn = listRow.querySelector("button.gantt-outcome");
    assert.ok(resultBtn);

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

    resultBtn.click();
    assert.equal(editorDialogOpen(), true);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});
