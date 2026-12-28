import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {openWeightModal, toFractions} from "../second_brain/web/gantt/gantt-weight-modal.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("openWeightModal enforces Σ = 100%, supports equal split and normalization, and handles 409 conflict", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    let failConflict = true;
    const ui = makeUI(doc, {
      api: async (endpoint, payload) => {
        calls.push({endpoint, payload});
        if (endpoint === "plan/okr/weights" && failConflict) {
          failConflict = false;
          const err = new Error("Revision conflict");
          err.status = 409;
          throw err;
        }
        return {ok: true};
      },
    });

    let saved = false;
    openWeightModal(ui, {
      scope: "objective",
      ownerId: "o1",
      title: "Цель 1",
      revision: "r1",
      items: [
        {id: "kr1", title: "КР 1", weight: "0.3"},
        {id: "kr2", title: "КР 2", weight: "0.2"},
        {id: "kr3", title: "КР 3", weight: "0"},
      ],
      onSaved: () => { saved = true; },
    });

    const form = doc.body.querySelector("form.kr-weight-modal");
    assert.ok(form);
    assert.match(form.querySelector(".kr-weight-sum").textContent, /50%/);
    assert.ok(form.querySelector(".kr-weight-sum").classList.contains("is-invalid"));

    // Invalid sum blocks submit
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), true);
    assert.match(form.textAll(), /равняться 100%/);
    assert.equal(calls.length, 0);

    // Normalize scales 30/20/0 -> 60/40/0
    const buttons = form.querySelectorAll(".kr-weight-actions button");
    buttons[1].click();
    assert.equal(form.querySelector('input[name="weight_kr1"]').value, "60");
    assert.equal(form.querySelector('input[name="weight_kr2"]').value, "40");
    assert.ok(form.querySelector(".kr-weight-sum").classList.contains("is-valid"));

    // Equal split across 3 -> 100% total
    buttons[0].click();
    assert.match(form.querySelector(".kr-weight-sum").textContent, /100%/);
    assert.ok(form.querySelector(".kr-weight-sum").classList.contains("is-valid"));

    // 409 keeps inputs intact
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), true);
    assert.match(form.textAll(), /Перечитать данные/);

    // Second submit succeeds with fractions summing to 1
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), false);
    assert.equal(saved, true);
    const req = calls.at(-1);
    assert.equal(req.endpoint, "plan/okr/weights");
    assert.equal(req.payload.scope, "objective");
    assert.equal(req.payload.ownerId, "o1");
    const totalFrac = req.payload.items.reduce((acc, it) => acc + Number(it.weight), 0);
    assert.ok(Math.abs(totalFrac - 1) < 1e-6);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("openWeightModal supports scope=key_result for KR initiatives", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const ui = makeUI(doc, {api: async (endpoint, payload) => { calls.push({endpoint, payload}); return {ok: true}; }});
    openWeightModal(ui, {
      scope: "key_result",
      ownerId: "kr1",
      title: "КР 1",
      items: [
        {id: "t1", title: "Задача 1", weight: "0.5"},
        {id: "t2", title: "Задача 2", weight: "0.5"},
      ],
    });
    assert.match(doc.body.querySelector(".editor-dialog-head").textAll(), /Веса инициатив в КР/);
    const form = doc.body.querySelector("form.kr-weight-modal");
    await form.trigger("submit");
    assert.equal(calls[0].payload.scope, "key_result");
    assert.deepEqual(calls[0].payload.items, [
      {id: "t1", weight: "0.5"},
      {id: "t2", weight: "0.5"},
    ]);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("toFractions and openWeightModal handle [0.001, 0.008, 100] and edge rounding sums cleanly", async () => {
  const dist = toFractions([0.001, 0.008, 100]);
  assert.deepEqual(dist, ["0.00001", "0.00008", "0.99991"]);
  assert.ok(Math.abs(dist.reduce((acc, v) => acc + Number(v), 0) - 1) <= 1e-6);

  const many = toFractions(Array(5000).fill(0.020008));
  assert.equal(many.length, 5000);
  assert.ok(many.every(v => Number(v) > 0));
  assert.ok(Math.abs(many.reduce((acc, v) => acc + Number(v), 0) - 1) <= 1e-6);

  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const ui = makeUI(doc, {api: async (endpoint, payload) => { calls.push({endpoint, payload}); return {ok: true}; }});
    openWeightModal(ui, {
      scope: "objective",
      ownerId: "o1",
      title: "Цель",
      items: [
        {id: "kr1", title: "КР 1", weight: "0"},
        {id: "kr2", title: "КР 2", weight: "0"},
        {id: "kr3", title: "КР 3", weight: "1"},
      ],
    });
    const form = doc.body.querySelector("form.kr-weight-modal");
    const i1 = form.querySelector('input[name="weight_kr1"]');
    const i2 = form.querySelector('input[name="weight_kr2"]');
    const i3 = form.querySelector('input[name="weight_kr3"]');

    // [0.001, 0.008, 100] exceeds 0.0001 tolerance and is blocked
    i1.value = "0.001";
    i2.value = "0.008";
    i3.value = "100";
    i3.dispatch("input");
    assert.ok(form.querySelector(".kr-weight-sum").classList.contains("is-invalid"));
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), true);
    assert.equal(calls.length, 0);

    // [0.0001, 0.0001, 99.9999] is within 0.0001 and preserves small weights without zeroing
    i1.value = "0.0001";
    i2.value = "0.0001";
    i3.value = "99.9999";
    i3.dispatch("input");
    assert.ok(form.querySelector(".kr-weight-sum").classList.contains("is-valid"));
    await form.trigger("submit");
    assert.equal(editorDialogOpen(), false);
    assert.deepEqual(calls.at(-1).payload.items, [
      {id: "kr1", weight: "0.000001"},
      {id: "kr2", weight: "0.000001"},
      {id: "kr3", weight: "0.999998"},
    ]);

    // [33.3333, 33.3333, 33.3333] sums to 99.9999 (within 0.0001) and distributes +1 unit to sum to 1
    openWeightModal(ui, {
      scope: "objective",
      ownerId: "o2",
      title: "Цель 2",
      items: [
        {id: "kr1", title: "КР 1", weight: "0"},
        {id: "kr2", title: "КР 2", weight: "0"},
        {id: "kr3", title: "КР 3", weight: "0"},
      ],
    });
    const form2 = doc.body.querySelector("form.kr-weight-modal");
    form2.querySelector('input[name="weight_kr1"]').value = "33.3333";
    form2.querySelector('input[name="weight_kr2"]').value = "33.3333";
    const lastInp = form2.querySelector('input[name="weight_kr3"]');
    lastInp.value = "33.3333";
    lastInp.dispatch("input");
    assert.ok(form2.querySelector(".kr-weight-sum").classList.contains("is-valid"));
    await form2.trigger("submit");
    assert.equal(editorDialogOpen(), false);
    const total = calls.at(-1).payload.items.reduce((acc, it) => acc + Number(it.weight), 0);
    assert.ok(Math.abs(total - 1) <= 1e-6);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});
