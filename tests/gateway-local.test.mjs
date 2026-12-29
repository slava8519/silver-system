import test from "node:test";
import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import path from "node:path";
import {fileURLToPath} from "node:url";
import {installDOM} from "./helpers/dom-fake.mjs";
import {localPanel} from "../second_brain/web/gateway/local.js";
import {gatewayPage} from "../second_brain/web/gateway/dashboard.js";
import {reviewQueue} from "../second_brain/web/gateway/review.js";
import {checkButton} from "../second_brain/web/gateway/setup.js";
import {renderDiagnostics} from "../second_brain/web/gateway/diagnostics.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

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

test("diagnostics handles foundInUserBin, onPath, multi-binding clients, all isolation modes, files_only caveats, and leaks nothing", () => {
  const {cleanup} = installDOM();
  try {
    const userBinEl = renderDiagnostics({
      onPath:false,
      foundInUserBin:true,
      project:{Codex:"gateway"},
      secret:"secret-bin-token",
    });
    const userBinText = userBinEl.querySelector(".gateway-install-status").textContent;
    assert.match(userBinText, /пользовательском каталоге bin/);
    assert.match(userBinText, /Настройте PATH или укажите полный путь/);
    assert.doesNotMatch(userBinText, /установите/i);
    assert.match(userBinText, /не подтверждает права источника или подключение/);
    assert.doesNotMatch(userBinEl.textContent, /secret-bin-token|\/Users\//);

    const onPathEl = renderDiagnostics({onPath:true, foundInUserBin:false, project:{Codex:"absent"}});
    assert.match(onPathEl.querySelector(".gateway-install-status").textContent, /доступна в PATH панели/);
    assert.match(onPathEl.querySelector(".gateway-install-status").textContent, /не подтверждает права источника или подключение/);

    const richPayload = {
      onPath:false,
      foundInUserBin:false,
      revision:"f".repeat(64),
      secret:"top-secret-value",
      clients:{
        "Claude Code":{
          status:"gateway",
          isolation:"isolated_subagent",
          verification:"files_only",
          path:"/Users/owner/.claude/agents/gw.md",
          bindings:[
            {name:"second-brain-gateway-prod", environment:"Prod_EU", revisionState:"match", state:"gateway", scope:"agent", command:"/opt/bin/python"},
            {name:"", environment:"", revisionState:"unknown", state:"unchecked", scope:"project"},
          ],
          warnings:["files_only"],
        },
        Codex:{
          status:"gateway",
          isolation:"role_subagent",
          verification:"files_only",
          bindings:[
            {name:"second-brain-gateway-catalog", environment:"Catalog_TEST", revisionState:"match", state:"gateway", scope:"project", revision:"a".repeat(64)},
            {name:"second-brain-gateway-ops", environment:"Ops_STAGE", revisionState:"stale", state:"stale", scope:"user"},
          ],
          warnings:["shared_parent_permissions", "unverified_client"],
        },
        Antigravity:{
          status:"unchecked",
          isolation:"shared_workspace_subagent",
          verification:"files_only",
          bindings:[
            {name:"second-brain-gateway-lab", environment:"Lab_1", revisionState:"unknown", state:"unchecked", scope:"project"},
          ],
          warnings:["hook_fallback_risk", "unprotected_main_window"],
        },
      },
    };
    const richEl = renderDiagnostics(richPayload);
    const richText = richEl.textContent;
    assert.equal(richEl.querySelectorAll(".gateway-client-card").length, 3);
    assert.equal(richEl.querySelectorAll(".gateway-binding-row").length, 5);
    assert.match(richText, /Claude Code/);
    assert.match(richText, /Codex/);
    assert.match(richText, /Antigravity/);
    assert.match(richText, /Prod_EU/);
    assert.match(richText, /second-brain-gateway-prod/);
    assert.match(richText, /Catalog_TEST/);
    assert.match(richText, /Ops_STAGE/);
    assert.match(richText, /Некорректная привязка/);
    assert.match(richText, /Проверка только по файлам: живые права сеанса клиента не подтверждены/);
    assert.match(richText, /Изоляция: изолированный субагент/);
    assert.match(richText, /Изоляция: ролевой субагент/);
    assert.match(richText, /Изоляция: субагент в общем пространстве/);
    assert.match(richText, /наследует права родительского сеанса/);
    assert.match(richText, /Основное окно клиента не защищено/);
    assert.match(richText, /перехватчик \(hook\)/);
    assert.match(richText, /не подтверждена в живом сеансе/);
    assert.doesNotMatch(richText, new RegExp("f".repeat(64) + "|" + "a".repeat(64) + "|top-secret-value|/Users/owner|/opt/bin/python"));

    for (const [mode, expected] of [
      ["separate_project", /Изоляция: отдельный проект/],
      ["isolated_subagent", /Изоляция: изолированный субагент/],
      ["role_subagent", /Изоляция: ролевой субагент/],
      ["shared_workspace_subagent", /Изоляция: субагент в общем пространстве/],
      ["none", /Изоляция: нет/],
      ["mixed", /Изоляция: смешанная/],
    ]) {
      const el = renderDiagnostics({
        onPath:true,
        clients:{Codex:{status:"gateway", isolation:mode, verification:"files_only", bindings:[], warnings:[]}},
      });
      assert.match(el.textContent, expected);
    }
  } finally { cleanup(); }
});

test("diagnostics renders foundInUserBin, clients, isolation modes, files_only caveats, and warnings in English", () => {
  const script = [
    'import assert from "node:assert/strict";',
    'import {installDOM} from "./tests/helpers/dom-fake.mjs";',
    'const {doc, cleanup} = installDOM();',
    'doc.documentElement.lang = "en";',
    'const {renderDiagnostics} = await import("./second_brain/web/gateway/diagnostics.js");',
    'const payload = {',
    '  onPath: false,',
    '  foundInUserBin: true,',
    '  revision: "e".repeat(64),',
    '  secret: "hidden-token",',
    '  clients: {',
    '    "Claude Code": { status: "gateway", isolation: "isolated_subagent", verification: "files_only", bindings: [{ name: "second-brain-gateway-a", environment: "Env_A", revisionState: "match", state: "gateway", scope: "agent" }], warnings: ["files_only"] },',
    '    Codex: { status: "gateway", isolation: "role_subagent", verification: "files_only", bindings: [{ name: "second-brain-gateway-b", environment: "Env_B", revisionState: "stale", state: "stale", scope: "project" }, { name: "second-brain-gateway-c", environment: "Env_C", revisionState: "unknown", state: "unchecked", scope: "user" }], warnings: ["shared_parent_permissions", "unverified_client"] },',
    '    Antigravity: { status: "unchecked", isolation: "shared_workspace_subagent", verification: "files_only", bindings: [], warnings: ["hook_fallback_risk", "unprotected_main_window"] },',
    '  },',
    '};',
    'const el = renderDiagnostics(payload);',
    'const text = el.textContent;',
    'assert.doesNotMatch(text, /[а-яё]/i);',
    'assert.match(text, /user bin directory/);',
    'assert.match(text, /Configure PATH or use the full path/);',
    'assert.doesNotMatch(text, /reinstall/i);',
    'assert.match(text, /File-only verification: live client session permissions are not confirmed/);',
    'assert.match(text, /Isolation: isolated subagent/);',
    'assert.match(text, /Isolation: role subagent/);',
    'assert.match(text, /Isolation: shared-workspace subagent/);',
    'assert.match(text, /Env_A/);',
    'assert.match(text, /second-brain-gateway-b/);',
    'assert.match(text, /Env_C/);',
    'assert.match(text, /inherits permissions from the parent client session/);',
    'assert.match(text, /Protection relies on a hook/);',
    'assert.doesNotMatch(text, new RegExp("e".repeat(64) + "|hidden-token"));',
    'for (const mode of ["separate_project", "none", "mixed"]) {',
    '  const card = renderDiagnostics({ onPath: true, clients: { Codex: { status: "absent", isolation: mode, verification: "files_only", bindings: [], warnings: [] } } });',
    '  assert.doesNotMatch(card.textContent, /[а-яё]/i);',
    '  assert.match(card.textContent, /Isolation:/);',
    '}',
    'cleanup();',
  ].join("\n");
  execFileSync(process.execPath, ["--input-type=module", "-e", script], {cwd:REPO_ROOT, stdio:"pipe"});
});
