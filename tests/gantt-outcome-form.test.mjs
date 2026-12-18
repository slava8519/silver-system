import test from "node:test";
import assert from "node:assert/strict";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {openOutcome} from "../second_brain/web/gantt/gantt-outcome-form.js";
import {appendGroupOutcome} from "../second_brain/web/gantt/gantt-detail-forms.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

function editor(t, values, key = "result/r") {
  const {doc, cleanup} = installDOM();
  t.after(() => {
    if (editorDialogOpen()) {
      leaveEditor(() => {});
      doc.body.querySelector(".editor-discard .button-secondary")?.click();
    }
    cleanup();
  });
  const writes = [];
  const ui = makeUI(doc, {api: async (route, payload) => writes.push({route, payload})});
  const outcome = {mode:"deadline", due:null, dueQuarter:null, confirmedOnTime:false, completed:null, ...values};
  const result = {id:"r", title:"Сравнить образцы", outcome};
  const plan = {id:"p", revision:"v1", objectives:[{id:"g", title:"Коллекция", outcome, results:[result]}]};
  openOutcome(ui, plan, key, null, () => {});
  return {form:doc.body.querySelector("form.outcome-form"), writes, ui, plan};
}

test("A KR planned start uses the plan revision, leaves delivery untouched and can equal its due date", async t => {
  const {form, writes} = editor(t, {due:"2027-03-12"});
  const {start, due} = form.elements;
  assert.equal(start.type, "date");
  assert.equal(start.value, "");
  assert.equal(start.max, due.value);
  start.value = due.value;
  await start.trigger("input");
  assert.equal(due.min, "2027-03-12");
  assert.match(form.querySelector(".outcome-preview").textContent, /Плановое начало 12\.03.*Срок 12\.03/);
  await form.trigger("submit");
  assert.deepEqual(writes, [{route:"plan/outcome", payload:{
    id:"p", ownerKey:"result/r", revision:"v1", mode:"deadline", start:"2027-03-12",
    due:"2027-03-12", dueQuarter:null, completed:null, confirmedOnTime:false, reason:"",
  }}]);
});

test("A metric KR can clear the start without replacing a quarter with an exact day", async t => {
  const {form, writes} = editor(t, {mode:"metric", start:"2027-01-15", dueQuarter:"2027-Q1"});
  const {start, quarter, precision} = form.elements;
  assert.equal(start.value, "2027-01-15");
  assert.equal(start.max, "2027-03-31");
  quarter.value = "Q2";
  await quarter.trigger("change");
  assert.equal(start.max, "2027-06-30");
  precision.value = "date";
  await precision.trigger("change");
  assert.equal(start.max, "");
  precision.value = "quarter";
  quarter.value = "Q1";
  start.value = "";
  await start.trigger("input");
  await form.trigger("submit");
  assert.equal(writes.length, 1);
  assert.equal(writes[0].payload.start, null);
  assert.equal(writes[0].payload.due, null);
  assert.equal(writes[0].payload.dueQuarter, "2027-Q1");
});

test("A start alone is visible in the KR details, history and preview", t => {
  const {form, ui, plan} = editor(t, {start:"2027-01-15",
    history:[{mode:"deadline", start:"2027-01-01", changedOn:"2026-12-18"}]});
  const facts = ui.node("div");
  facts.append(ui.node("dl", "gantt-facts"));
  appendGroupOutcome(ui, facts, null, {kind:"key_result", id:"r"}, {plan}, true);
  assert.match(facts.textContent, /Плановое начало 15\.01\.2027/);
  assert.match(form.querySelector("details").textContent, /Плановое начало 01\.01\.2027/);
  const preview = form.querySelector(".outcome-preview");
  assert.equal(preview.hidden, false);
  assert.match(preview.textContent, /Плановое начало 15\.01/);
});

test("Saving a legacy KR without a start makes no change", async t => {
  const {form, writes} = editor(t, {due:"2027-01-29"});
  await form.trigger("submit");
  assert.equal(editorDialogOpen(), false);
  assert.equal(writes.length, 0);
});

test("Objective edits never include the KR start field", async t => {
  const {form, writes} = editor(t, {}, "objective/g");
  assert.equal(form.elements.start, undefined);
  form.elements.due.value = "2027-01-29";
  await form.trigger("submit");
  assert.equal(writes.length, 1);
  assert.equal("start" in writes[0].payload, false);
});
