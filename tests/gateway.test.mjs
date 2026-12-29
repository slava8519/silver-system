import test from "node:test";
import assert from "node:assert/strict";
import {installDOM} from "./helpers/dom-fake.mjs";
import {connectionsFor, gatewayPage} from "../second_brain/web/gateway/dashboard.js";
import {access, journal, permissions} from "../second_brain/web/gateway/status.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";
import {gatewayPlan, validSourceKey} from "../second_brain/web/gateway/actions.js";
import {parentView} from "../second_brain/web/app/workspace-navigation.js";

const sources = ["metrics", "logs", "code"].map(id => ({
  id, group:"group", paused:id === "code", allowed:2, denied:1, errors:1, active:0, cooldown:id === "metrics" ? 9 : 0,
  tools:[{name:"read", timeout:15, maxWindow:600, maxRows:50, cost:10}]
}));
const status = {
  configured:true, revision:"a".repeat(64), profile:"demo", sources,
  groups:[{id:"group", active:0, calls:3, units:30, concurrency:1, perMinute:8, unitsPerMinute:40}],
  events:[{time:"2026-12-01T10:01:02Z", source:"logs", tool:"read", outcome:"denied", reason:"window", durationMs:0}]
};

test("connection filter matches exact environment keys and never selects an unrelated source", () => {
  const match = connectionsFor(sources, ["metrics-2","logs","code"], "metrics");
  assert.deepEqual(match, {matches:sources.slice(1), missing:["metrics-2"], selected:undefined});
  assert.equal(connectionsFor(sources, null).selected.id, "metrics");
  assert.equal(connectionsFor(sources, []).selected, undefined);
  assert.equal(connectionsFor(sources, ["logs"]).selected.id, "logs");
  assert.equal(parentView("#gateway?source=logs"), "#gateway");
  assert.equal(parentView("#gateway"), "#environments");
});

test("gateway prompts only include validated keys, specific checks, and read-only planning", () => {
  const prompt = gatewayPlan({key:"logs-lab", task:"edit", category:"logs", environmentId:"n1", command:"never"});
  assert.match(prompt, /^\$brain-gateway /);
  assert.match(prompt, /логов ограничь сервис/);
  assert.match(prompt, /ID окружения · n1/);
  assert.match(prompt, /не применяй/);
  assert.doesNotMatch(prompt, /never/);
  for (const key of ["", "second-brain", "second-brain-mcp", "second-brain-gateway", "Logs", "logs\ncontext", "logs__search", "https://logs", "a".repeat(33)]) {
    assert.equal(gatewayPlan({key, task:"edit", category:"metrics"}), "");
  }
  assert.doesNotMatch(gatewayPlan({key:"code", task:"check", category:"code"}), /репозитории/);
});

test("gateway status separates pause and cooldown and never renders raw diagnostic or policy fields", () => {
  const {cleanup} = installDOM();
  try {
    assert.deepEqual(sources.map(access), ["Защитная пауза", "Включён", "Приостановлен"]);
    const events = journal([...status.events, {...status.events[0], reason:"sensitive diagnostic"}]);
    assert.match(events.textContent, /Слишком большой интервал/);
    assert.doesNotMatch(events.textContent, /sensitive diagnostic/);
    const tools = permissions({...sources[1], url:"sensitive location"});
    assert.match(tools.textContent, /logs__read/);
    assert.match(tools.textContent, /10 мин/);
    assert.doesNotMatch(tools.textContent, /sensitive/);
  } finally { cleanup(); }
});

test("gateway page reads local summaries only, binds requests to the vault, and fails closed on stale environment IDs", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const view = doc.createElement("main");
    const calls = [];
    let state = {configured:false};
    const api = async (endpoint, payload, binding) => {
      calls.push(endpoint);
      assert.equal(payload, undefined);
      if (endpoint === "planning-vault") return {name:"Local", binding:"vault"};
      assert.equal(binding, "vault");
      if (endpoint === "gateway") return state;
      if (endpoint === "record?id=n1") return {id:"n1", title:"Delivery", environment:{sections:{sources:"- mcp: logs"}}};
      return {id:"unrelated"};
    };
    await gatewayPage(view, new URLSearchParams(), api);
    assert.equal(view.querySelector(".environment-nav [aria-current]").href, "#gateway");
    assert.ok(view.querySelector('.environment-nav a[href="#environments"]'));
    assert.match(view.textContent, /Внешние источники через Gateway/);
    assert.match(view.textContent, /локально через CLI и веб без Gateway/);
    assert.equal(view.querySelector(".gateway-empty .button-primary").textContent, "Добавить источник");
    assert.doesNotMatch(view.textContent, /Подключить это хранилище|повседневный доступ|doctor/);
    assert.equal(view.querySelector(".gateway-activity"), null);
    state = status;
    await gatewayPage(view, new URLSearchParams({environment:"n1"}), api);
    assert.equal(view.querySelectorAll(".gateway-row").length, 1);
    assert.equal(view.querySelectorAll("meter").length, 3);
    assert.match(view.querySelector(".gateway-detail").textContent, /logs__read/);
    assert.deepEqual(calls, ["planning-vault", "gateway", "planning-vault", "gateway", "record?id=n1"]);
    await assert.rejects(() => gatewayPage(view, new URLSearchParams({environment:"missing"}), api), /не найдено/);
  } finally { cleanup(); }
});

test("gateway refresh restores the previous action state after a failed read", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const view = doc.createElement("main");
    let fail = false;
    await gatewayPage(view, new URLSearchParams("source=logs"), async endpoint => {
      if (fail) throw Error("Offline");
      if (endpoint === "planning-vault") return {name:"Local", binding:"vault"};
      return status;
    });
    const refresh = view.querySelector('[data-action="refresh"]');
    const toggle = view.querySelector('[data-action="toggle-access"]');
    fail = true;
    for (const disabled of [true, false]) {
      toggle.disabled = disabled;
      await refresh.trigger("click");
      assert.equal(refresh.disabled, false);
      assert.equal(toggle.disabled, disabled);
      assert.match(view.querySelector(".gateway-alert").textContent, /Offline/);
    }
  } finally { cleanup(); }
});

test("proposed caps respect supported ranges and never override the check-only action", () => {
  const values = {key:"logs", category:"logs", task:"edit", profile:"test", environmentId:"n1", limits:{window:15, rows:30}};
  const prompt = gatewayPlan(values);
  assert.match(prompt, /Профиль · test/);
  assert.match(prompt, /Окно, мин · 15/);
  assert.match(prompt, /Строк за запрос · 30/);
  assert.doesNotMatch(gatewayPlan({...values, task:"check"}), /Окно, мин/);
  for (const limits of [{window:0}, {timeout:121}, {rows:"1.2"}, {concurrency:65}]) {
    assert.equal(gatewayPlan({...values, limits}), "");
  }
});

test("pause confirms its scope, handles a stale revision and never retries the mutation", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const view = doc.createElement("main");
    doc.body.append(view);
    const writes = [];
    async function api(endpoint, payload, binding) {
      if (endpoint === "planning-vault") return {name:"Local", binding:"vault"};
      if (!payload) return status;
      writes.push({endpoint, payload, binding});
      throw Object.assign(new Error("conflict"), {status:409});
    }
    await gatewayPage(view, new URLSearchParams("source=logs"), api);
    view.querySelector('[data-action="toggle-access"]').click();
    assert.equal(writes.length, 0);
    const dialog = doc.querySelector(".gateway-dialog");
    assert.match(dialog.textContent, /во всех сеансах профиля/);
    const submit = dialog.querySelector(".button-primary");
    submit.click();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(writes, [{endpoint:"gateway", binding:"vault", payload:{source:"logs", paused:true, revision:status.revision}}]);
    assert.match(dialog.querySelector(".field-error").textContent, /обновите список/);
    assert.ok(submit.disabled);
    assert.equal(view.querySelector(".gateway-detail .gateway-badge").textContent, "Включён");
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("validSourceKey rejects second-brain-gateway and suffixed second-brain-gateway-<slug> names", () => {
  for (const rejected of [
    "",
    "second-brain",
    "secondbrain",
    "second-brain-mcp",
    "secondbrain-mcp",
    "second-brain-gateway",
    "secondbrain-gateway",
    "second-brain-gateway-catalog",
    "second-brain-gateway-a1-b2",
    "secondbrain-gateway-test",
  ]) {
    assert.equal(validSourceKey(rejected), false, `Expected rejection for ${rejected}`);
    assert.equal(gatewayPlan({key:rejected, task:"add", category:"metrics"}), "");
  }
  for (const accepted of ["orders-logs", "metrics-2", "gateway-proxy", "second-brain-docs"]) {
    assert.equal(validSourceKey(accepted), true, `Expected acceptance for ${accepted}`);
  }
});
