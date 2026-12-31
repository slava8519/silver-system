import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {openCarryoverModal as fromForms} from "../second_brain/web/gantt/gantt-okr-forms.js";
import {isFinishedTask, nextQuarterPeriod, openCarryoverModal} from "../second_brain/web/gantt/gantt-carryover-modal.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("nextQuarterPeriod and isFinishedTask handle quarter rollover and completion variants", () => {
  assert.equal(nextQuarterPeriod({period: "2026-Q4"}), "2027-Q1");
  assert.equal(nextQuarterPeriod({period: "2026-Q2"}), "2026-Q3");
  assert.match(nextQuarterPeriod({}), /^\d{4}-Q[1-4]$/);

  assert.equal(isFinishedTask({id: "t1", completed: "2026-12-02"}), true);
  assert.equal(isFinishedTask({id: "t2", statusGroup: "cancelled"}), true);
  assert.equal(isFinishedTask({id: "t3", terminalState: "completion"}), true);
  assert.equal(isFinishedTask({id: "t3b", terminalState: {kind: "finished", source: "status"}}), true);
  assert.equal(isFinishedTask({id: "t4", path: "Archive/Tasks/done.md"}), true);
  assert.equal(isFinishedTask({id: "t5", status: "completed"}), true);
  assert.equal(isFinishedTask({id: "t5b", resolution: {status: "cancelled"}}), true);
  assert.equal(isFinishedTask({id: "t5c", archived: true}), true);
  assert.equal(isFinishedTask({id: "t6", statusGroup: "active", due: "2026-10-15"}), false);
});

test("openCarryoverModal blocks draft plans and runs 2-step preview -> confirm flow", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const board = {
      objectives: [
        {
          id: "g1",
          title: "Цель 1",
          results: [
            {id: "kr1", title: "КР 1.1", taskIds: ["t_open", "t_done"]},
          ],
        },
        {
          id: "g_excl",
          title: "Цель 3",
          exclusion: {reason: "Вне скоупа"},
          results: [
            {id: "kr_excl", title: "КР 3.1", exclusion: {reason: "Отложен"}, taskIds: ["t_excl"]},
          ],
        },
      ],
      items: [
        {id: "t_open", title: "Незавершённая задача", statusGroup: "active", due: "2026-10-15"},
        {id: "t_done", title: "Завершённая 3.1.x1", completed: "2026-12-02"},
        {id: "t_excl", title: "Задача из исключённого КР", statusGroup: "active", due: "2027-01-20"},
      ],
    };
    const plansCatalog = {
      items: [
        {id: "p_src", title: "Q4", status: "closed", period: "2026-Q4"},
        {id: "p_draft", title: "Существующий черновик", status: "draft", period: "2027-Q1"},
      ],
    };

    const ui = makeUI(doc, {
      api: async (endpoint, payload) => {
        calls.push({endpoint, payload});
        if (endpoint.startsWith("plan/okr-board")) return board;
        if (endpoint === "plans") return plansCatalog;
        if (endpoint === "plan/carryover" && payload.preview) {
          return {
            token: "tok-123",
            counts: {objectives: 2, results: 2, tasks: 2, skippedTasks: 1, staleDueTasks: 1},
            warnings: ["У 1 перенесённых задач срок (due) раньше начала периода 2027-01-01."],
            staleDueTasks: [{id: "t_open", title: "Незавершённая задача", due: "2026-10-15"}],
            skippedTasks: [{id: "t_done", title: "Завершённая 3.1.x1", reason: "completed"}],
          };
        }
        return {id: "p_new", targetPlanId: "p_new", applied: true};
      },
    });

    assert.equal(typeof fromForms, "function");
    assert.equal(openCarryoverModal(ui, {plan: {id: "p_draft", status: "draft"}}), null);

    let doneRes = null;
    const dialog = openCarryoverModal(ui, {
      plan: {id: "p_src", title: "План Q4", status: "closed", period: "2026-Q4"},
      onDone: res => { doneRes = res; },
    });
    assert.ok(dialog);
    assert.equal(editorDialogOpen(), true);
    await new Promise(resolve => setTimeout(resolve, 0));

    const form = doc.body.querySelector("form.kr-carryover-modal");
    assert.ok(form);
    assert.doesNotMatch(form.textAll(), /\[object\s/);
    assert.equal(form.querySelector('input[name="period"]').value, "2027-Q1");
    assert.equal(form.querySelector('input[name="goal_g1"]').checked, true);
    assert.equal(form.querySelector('input[name="task_kr1_t_open"]').checked, true);
    assert.equal(form.querySelector('input[name="task_kr1_t_done"]').checked, false);
    assert.equal(form.querySelector('input[name="goal_g_excl"]').checked, false);
    assert.equal(form.querySelector('input[name="kr_kr_excl"]').checked, false);

    // Select excluded KR + its task and change mode to keep
    const krExclCb = form.querySelector('input[name="kr_kr_excl"]');
    krExclCb.checked = true;
    await krExclCb.trigger("change");
    assert.equal(form.querySelector('input[name="goal_g_excl"]').checked, true);
    assert.equal(form.querySelector('input[name="task_kr_excl_t_excl"]').checked, true);
    const modeSel = form.querySelector('select[name="mode_kr_excl"]');
    modeSel.value = "keep";

    // Preview step
    await form.trigger("submit");
    const previewCall = calls.find(c => c.endpoint === "plan/carryover");
    assert.equal(previewCall.payload.preview, true);
    assert.equal(previewCall.payload.selection.length, 2);
    assert.deepEqual(previewCall.payload.selection[0].results[0].taskIds, ["t_open"]);
    assert.equal(previewCall.payload.selection[1].results[0].mode, "keep");

    const previewBox = form.querySelector(".kr-carryover-preview");
    assert.equal(previewBox.hidden, false);
    assert.match(previewBox.textAll(), /Незавершённая задача/);
    assert.match(previewBox.textAll(), /Завершённая 3.1.x1/);

    // Input change clears pending preview; re-preview and confirm into existing draft
    const targetSel = form.querySelector('select[name="targetPlanId"]');
    targetSel.value = "p_draft";
    await targetSel.trigger("change");
    await targetSel.trigger("input");
    assert.equal(previewBox.hidden, true);
    assert.equal(form.querySelector('input[name="title"]').disabled, true);

    await form.trigger("submit");
    const confirmBtn = form.querySelector("button.button-primary");
    assert.equal(confirmBtn.hidden, false);
    await confirmBtn.click();

    const applyCall = calls.filter(c => c.endpoint === "plan/carryover").at(-1);
    assert.equal(applyCall.payload.preview, false);
    assert.equal(applyCall.payload.token, "tok-123");
    assert.equal(applyCall.payload.targetPlanId, "p_draft");
    assert.equal(applyCall.payload.title, undefined);
    assert.deepEqual(doneRes, {id: "p_new", targetPlanId: "p_new", applied: true});
    assert.equal(editorDialogOpen(), false);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("openCarryoverModal handles conflict error on submit", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc, {
      api: async endpoint => {
        if (endpoint.startsWith("plan/okr-board")) return {objectives: [{id: "g1", title: "G1", results: [{id: "r1", title: "R1", taskIds: []}]}], items: []};
        if (endpoint === "plans") return {items: []};
        if (endpoint === "plan/carryover") {
          const err = new Error("Conflict");
          err.status = 409;
          throw err;
        }
        return {};
      },
    });
    openCarryoverModal(ui, {plan: {id: "p1", status: "active", period: "2026-Q4"}});
    await new Promise(resolve => setTimeout(resolve, 0));
    const form = doc.body.querySelector("form.kr-carryover-modal");
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), true);
    assert.match(form.querySelector('[role="alert"]').textAll(), /Перечитать данные/);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});
