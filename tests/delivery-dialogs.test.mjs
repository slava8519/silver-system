import test from "node:test";
import assert from "node:assert/strict";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";
import {addFragment} from "../second_brain/web/gantt/delivery-fragment.js";
import {openTransfer} from "../second_brain/web/gantt/delivery-transfer.js";

test("delivery-fragment preserves draft on 409, renders renderConflictAction, and restores focus", async t => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/p1?tab=report"});
  t.after(() => {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  });
  let wentTo = null;
  let scrolled = 0;
  const ui = makeUI(doc, {go: hash => { wentTo = hash; }});
  const panel = doc.createElement("div");
  doc.body.append(panel);
  const goal = {
    id: "g1",
    title: "Цель 1",
    results: [{id: "r1", title: "КР 1", outcome: {due: "2026-12-20"}}],
    summary: {status: "current", text: "Исходный текст"},
  };
  addFragment(ui, panel, goal, "summary", {
    editing: true,
    presenting: false,
    onFragments: async () => {
      throw Object.assign(new Error("Конфликт ревизии фрагмента"), {status: 409});
    },
  });

  const editBtn = panel.querySelector('button[data-fragment="summary"]');
  editBtn.focus();
  editBtn.click();

  const dialog = doc.body.querySelector("dialog.editor-dialog");
  assert.ok(dialog);
  const form = dialog.querySelector("form.period-form");
  const errors = form.querySelector(".gantt-status");
  assert.equal(errors.getAttribute("aria-live"), "polite");
  errors.scrollIntoView = () => { scrolled += 1; };

  const textarea = form.querySelector("textarea");
  textarea.value = "Обновлённое саммари";
  const submit = form.querySelector('button[type="submit"]');
  submit.focus();
  await form.trigger("submit");

  assert.equal(editorDialogOpen(), true);
  assert.equal(form.inert, false);
  assert.equal(submit.disabled, false);
  assert.equal(textarea.value, "Обновлённое саммари");
  assert.equal(scrolled, 1);
  assert.match(errors.textAll(), /Конфликт ревизии фрагмента/);
  const reloadBtn = errors.querySelector("button");
  assert.ok(reloadBtn);
  assert.equal(reloadBtn.textContent, "Перечитать данные");
  assert.equal(doc.activeElement, submit);

  reloadBtn.click();
  const discard = dialog.querySelector("dialog.editor-discard");
  assert.ok(discard);
  discard.querySelector("button.button-secondary").click();
  assert.equal(editorDialogOpen(), false);
  assert.equal(wentTo, "#plan/p1?tab=report");
  assert.equal(doc.activeElement, editBtn);
});

test("delivery-transfer preserves preview and inputs on 409 without calling reset(), and restores focus", async t => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#plan/p1?tab=report"});
  t.after(() => {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  });
  let wentTo = null;
  let scrolled = 0;
  let calls = 0;
  const ui = makeUI(doc, {
    go: hash => { wentTo = hash; },
    api: async (endpoint, body) => {
      if (endpoint === "plans") {
        return {items: [{id: "p2", title: "Следующий план", status: "active"}]};
      }
      if (endpoint === "plan?id=p2") {
        return {revision: "rev-p2", objectives: [{id: "g2", title: "Новая цель"}]};
      }
      if (endpoint === "plan/result-transfer") {
        calls += 1;
        if (calls === 1) {
          return {
            applied: false,
            token: "tok-1",
            from: "2026-12",
            to: "2027-01",
            originalCount: 2,
            activeCount: 1,
            before: 50,
            after: 75,
            suggestedWeight: 0.5,
            targetBefore: 40,
            targetAfter: 40,
            weightsBefore: {},
            weightsAfter: {},
            weightsTitles: {},
            workTitles: {},
            dependencies: [],
          };
        }
        throw Object.assign(new Error("Конфликт переноса КР"), {status: 409});
      }
      return {};
    },
  });

  const trigger = doc.createElement("button");
  doc.body.append(trigger);
  trigger.focus();

  openTransfer(
    ui,
    {id: "p1", revision: "rev-p1"},
    {id: "r1", title: "КР 1"},
    trigger,
    async () => {},
  );

  // Flush async plans fetch
  await Promise.resolve();
  await Promise.resolve();

  const dialog = doc.body.querySelector("dialog.editor-dialog");
  const form = dialog.querySelector("form.transfer-form");
  const feedback = form.querySelector(".gantt-status");
  assert.equal(feedback.getAttribute("aria-live"), "polite");
  feedback.scrollIntoView = () => { scrolled += 1; };

  const targetPlan = form.querySelector('select[name="targetPlanId"]');
  targetPlan.value = "p2";
  await targetPlan.trigger("change");

  const targetGoal = form.querySelector('select[name="targetObjectiveId"]');
  targetGoal.value = "g2";
  const reason = form.querySelector('input[name="reason"]');
  reason.value = "Переносим по решению заказчика";
  const srcPath = form.querySelector('input[name="sourcePath"]');
  srcPath.value = "Notes/Log.md";
  const srcLine = form.querySelector('input[name="sourceLine"]');
  srcLine.value = "12";
  const srcQuote = form.querySelector('input[name="sourceQuote"]');
  srcQuote.value = "Цитата";

  const submit = form.querySelector('button[type="submit"]');
  submit.focus();
  await form.trigger("submit");

  const preview = form.querySelector(".outcome-preview");
  assert.equal(preview.hidden, false);
  assert.equal(submit.textContent, "Подтвердить перенос");

  // Second submit hits 409: reset() must NOT run, preview and inputs stay intact
  await form.trigger("submit");

  assert.equal(editorDialogOpen(), true);
  assert.equal(form.inert, false);
  assert.equal(submit.disabled, false);
  assert.equal(preview.hidden, false);
  assert.equal(submit.textContent, "Подтвердить перенос");
  assert.equal(reason.value, "Переносим по решению заказчика");
  assert.equal(srcPath.value, "Notes/Log.md");
  assert.equal(scrolled, 1);
  assert.match(feedback.textAll(), /Конфликт переноса КР/);
  const reloadBtn = feedback.querySelector("button");
  assert.ok(reloadBtn);
  assert.equal(reloadBtn.textContent, "Перечитать данные");
  assert.equal(doc.activeElement, submit);

  reloadBtn.click();
  const discard = dialog.querySelector("dialog.editor-discard");
  assert.ok(discard);
  discard.querySelector("button.button-secondary").click();
  assert.equal(editorDialogOpen(), false);
  assert.equal(wentTo, "#plan/p1?tab=report");
  assert.equal(doc.activeElement, trigger);
});
