import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {previewChange} from "../second_brain/web/gantt/gantt-edit-preview.js";
import {membershipButton} from "../second_brain/web/gantt/gantt-scope.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("a move preview is bound to the task, destination and both revisions even without change events", async () => {
  const {doc, cleanup} = installDOM();
  try {
    let transfers = 0;
    const calls = [];
    const api = async (path, payload) => {
      if (path === "plans") return {items:[
        {id:"q4", title:"Q4", revision:"r4", status:"active"},
        {id:"archive", title:"Archive", revision:"old", status:"closed"},
        {id:"q1", title:"Next", revision:"r1", status:"active"},
        {id:"q2", title:"Next", revision:"r2", status:"active"},
      ]};
      assert.equal(path, "plan/membership");
      calls.push(payload);
      if (payload.token) throw Object.assign(Error("Stale target"), {status:409});
      return {changed:true, token:"preview-" + payload.targetPlanId, before:"83", after:"83",
        children:[{title:"Child"}], metricPoints:[{resultId:"r"}], successors:[{title:"Next dispatch"}]};
    };
    const ui = makeUI(doc, {api});
    const plan = {id:"q4", title:"Q4", revision:"r4", status:"active"};
    const row = {id:"task", title:"Work"};
    assert.equal(membershipButton(ui, {...plan, status:"closed"}, row), null);
    assert.equal(membershipButton(ui, {...plan, scope:"project"}, row), null);
    const trigger = membershipButton(ui, plan, row, () => { transfers++; });
    doc.body.append(trigger);
    trigger.click();
    const form = doc.body.querySelector(".editor-dialog form");
    const action = form.querySelector("select");
    action.value = "move";
    await action.trigger("change");
    const target = form.querySelector("select[name=targetPlanId]");
    assert.deepEqual(target.querySelectorAll("option").map(item => item.value), ["", "q1", "q2"]);
    target.value = "q1";
    await form.trigger("submit");
    assert.deepEqual(calls[0], {id:"q4", revision:"r4", taskId:"task", present:false, targetPlanId:"q1", targetRevision:"r1"});
    assert.match(form.textAll(), /Child/);
    assert.match(form.textAll(), /контрольными точками/);
    assert.match(form.textAll(), /Next dispatch/);
    target.value = "q2";
    await form.trigger("submit");
    assert.deepEqual(calls[1], {...calls[0], targetPlanId:"q2", targetRevision:"r2"});
    await form.trigger("submit");
    assert.deepEqual(calls[2], {...calls[1], token:"preview-q2"});
    assert.equal(transfers, 0);
    assert.match(form.textAll(), /Stale target/);
    assert.match(form.textAll(), /Перечитать план/);
    assert.equal(editorDialogOpen(), true);
    assert.equal(form.querySelector(".gantt-plan-preview").textAll(), "");
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    doc.body.querySelector(".editor-discard .button-secondary")?.click();
    cleanup();
  }
});

test("last KR unlink shows the row loss and cannot commit a no-op preview", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const ui = makeUI(doc, {api: async (route, payload) => {
      calls.push({route, payload});
      return {changed:false, leavesPlan:true, token:"ignored"};
    }});
    const form = ui.node("form"), button = ui.button("Unlink");
    const preview = previewChange(ui, form, button, () => ({route:"plan/okr/unlink", payload:{id:"kr", taskId:"one"}}));
    assert.equal(await preview(), null);
    assert.match(form.textAll(), /последняя связь/);
    assert.equal(await preview(), null);
    assert.equal(calls.length, 2);
    assert.ok(calls.every(call => call.payload.preview && !call.payload.token));
  } finally { cleanup(); }
});
