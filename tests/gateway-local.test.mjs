import test from "node:test";
import assert from "node:assert/strict";
import {installDOM} from "./helpers/dom-fake.mjs";
import {localPanel} from "../second_brain/web/gateway/local.js";
import {reviewQueue} from "../second_brain/web/gateway/review.js";
import {checkButton} from "../second_brain/web/gateway/setup.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

const local = {
  paused:false, pending:[], unknown:[], unresolved:0, events:[], sessions:{}, operations:[],
  modes:["daily"], tools:["record_get", "record_write", "open_web"], latest:null
};

test("a prepared profile is distinct from a successful session and claims no external access", () => {
  const {cleanup} = installDOM();
  try {
    const ready = localPanel({local}, {}, assert.fail);
    assert.match(ready.textContent, /Профиль готов/);
    assert.doesNotMatch(ready.textContent, /Подключение проверено|Расследование/);
    assert.match(ready.textContent, /Чтение, запись и веб/);
    const latest = {tool:"record_get", time:"2026-04-04T22:52:15Z", durationMs:7};
    const connected = localPanel({local:{...local, latest, sessions:{daily:1}}}, {}, assert.fail);
    assert.match(connected.textContent, /Подключение проверено/);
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
      return {onPath:false, project:{"Claude Code":"direct", Codex:"stale"}, secret:"forbidden"};
    }}, true);
    assert.equal(trigger.textContent, "Подключить это хранилище");
    trigger.click();
    await new Promise(resolve => setImmediate(resolve));
    const content = doc.querySelector(".gateway-checks").textContent;
    assert.match(content, /прямое подключение/);
    assert.match(content, /Устаревшая ревизия/);
    assert.doesNotMatch(content, /forbidden/);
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
