import test from "node:test";
import assert from "node:assert/strict";
import {installDOM} from "./helpers/dom-fake.mjs";
import {localPanel} from "../second_brain/web/gateway/local.js";
import {gatewayPage} from "../second_brain/web/gateway/dashboard.js";
import {reviewQueue} from "../second_brain/web/gateway/review.js";
import {checkButton} from "../second_brain/web/gateway/setup.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

const local = {
  paused:false, pending:[], unknown:[], unresolved:0, events:[], sessions:{}, operations:[],
  modes:["daily"], tools:["record_get", "record_write", "open_web"], latest:null
};

test("a review link selects only its pending request and never submits a decision", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const view = doc.createElement("main");
    doc.body.append(view);
    const pending = ["a", "b", "c"].map(key => ({
      id:key.repeat(24), tool:"record_lifecycle", expires:"2026-04-04T22:52:15Z", approved:key === "c"
    }));
    const api = async (path, body) => {
      assert.equal(body, undefined);
      if (path === "planning-vault") return {name:"Test", binding:"vault"};
      assert.equal(path, "gateway");
      return {configured:true, profile:"demo", local:{...local, pending}};
    };
    const open = id => gatewayPage(view, new URLSearchParams({confirmation:id}), api);
    for (const id of ["bad", "d".repeat(24), pending[2].id]) {
      await open(id);
      assert.equal(editorDialogOpen(), false);
    }
    await open(pending[1].id);
    assert.ok(doc.querySelector(".editor-dialog-head").textContent.includes(pending[1].id));
    assert.equal(doc.querySelector("dialog .button-primary").disabled, true);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("Gateway confirmation accepts full-size input and only unlocks a definitive validation rejection", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const pending = [{id:"p", tool:"record_write", expires:"2026-04-04T22:52:15Z"}];
    const statuses = [400, 409];
    const panel = reviewQueue({...local, pending}, async () => {
      throw Object.assign(new Error("rejected"), {status:statuses.shift()});
    }, assert.fail);
    panel.querySelector("[data-action=approve]").click();
    const input = doc.querySelector("dialog textarea");
    assert.ok(input.maxLength > 4 * 1024 * 1024);
    input.value = '["record_write",{}]';
    input.dispatch("input");
    const confirm = doc.querySelector("dialog .button-primary");
    await confirm.trigger("click");
    assert.equal(input.readOnly, false);
    assert.equal(confirm.disabled, false);
    await confirm.trigger("click");
    assert.equal(input.readOnly, true);
    assert.equal(confirm.disabled, true);
    assert.equal(statuses.length, 0);
    doc.querySelector("dialog .button-secondary").click();
    assert.equal(editorDialogOpen(), false);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("legacy profiles expose their history without suggesting new local connections", () => {
  const {cleanup} = installDOM();
  try {
    const ready = localPanel({local}, {}, assert.fail);
    assert.match(ready.textContent, /Журнал прежнего подключения/);
    assert.doesNotMatch(ready.textContent, /Подключение проверено|Расследование/);
    assert.equal(ready.querySelector('[data-action="toggle-local"]'), null);
    const latest = {tool:"record_get", time:"2026-04-04T22:52:15Z", durationMs:7};
    const connected = localPanel({local:{...local, latest, sessions:{daily:1}}}, {}, assert.fail);
    assert.match(connected.textContent, /Последний успешный вызов/);
    assert.match(connected.textContent, /7 мс/);
    assert.equal(connected.querySelectorAll("meter").length, 0);
  } finally { cleanup(); }
});

test("checking installation displays safe project hints and never posts a configuration", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const trigger = checkButton({vault:{binding:"bound"}, api:async (...args) => {
      calls.push(args);
      return {onPath:false, project:{"Claude Code":"direct", Codex:"stale", Antigravity:"legacy"}, secret:"forbidden"};
    }});
    assert.equal(trigger.textContent, "Проверить установку");
    trigger.click();
    await new Promise(resolve => setImmediate(resolve));
    const content = doc.querySelector(".gateway-checks").textContent;
    assert.match(content, /прямое подключение/);
    assert.match(content, /Устаревшая ревизия/);
    assert.match(content, /Старый профиль/);
    assert.doesNotMatch(content, /forbidden|doctor/);
    const plan = doc.querySelector("dialog textarea").value;
    assert.match(plan, /внешних источников/);
    assert.match(plan, /отдельного клиента/);
    assert.doesNotMatch(plan, /повседневный доступ|doctor/);
    assert.deepEqual(calls, [["gateway?inspect=1", undefined, "bound"]]);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("an uncertain receipt offers an explicit check, never a repeated write", () => {
  const {doc, cleanup} = installDOM();
  try {
    const unknown = [{id:"fa11", tool:"record_write", time:"2026-04-04T22:52:15Z", secret:"forbidden"}];
    const panel = reviewQueue({...local, unresolved:1, unknown}, assert.fail, assert.fail);
    assert.match(panel.textContent, /Исход записи неизвестен/);
    assert.doesNotMatch(panel.textContent, /forbidden/);
    panel.querySelector("[data-action=reconcile]").click();
    assert.match(doc.querySelector("dialog").textContent, /До сверки не повторяйте запись/);
    doc.querySelector("dialog .button-secondary").click();
    assert.equal(editorDialogOpen(), false);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});
