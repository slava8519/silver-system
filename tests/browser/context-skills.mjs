import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {setTimeout as delay} from "node:timers/promises";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

const [portFile, url, rawFixture] = process.argv.slice(2);
const {lang, vaultRoot, ids, titles, targets, cli: [python, ...cliArgs]} = JSON.parse(rawFixture);
const L = lang === "en" ? {
  emptyText: "No linked skills yet.",
  createSkillBtn: "Create skill",
  bindExistingBtn: "Bind existing",
  whyBtn: "Why this choice?",
  editSkillBtn: "Edit",
  editBindingBtn: "Edit binding",
  pauseBtn: "Pause",
  firstApprovalRe: /First approval/,
  simulateBtn: "Simulate selection",
  staleMsgRe: /state has changed/i,
  refreshRevBtn: "Refresh revision",
} : {
  emptyText: "Связанных навыков пока нет.",
  createSkillBtn: "Создать навык",
  bindExistingBtn: "Привязать существующий",
  whyBtn: "Почему так?",
  editSkillBtn: "Изменить",
  editBindingBtn: "Изменить связь",
  pauseBtn: "Приостановить",
  firstApprovalRe: /Первое одобрение/,
  simulateBtn: "Смоделировать выбор",
  staleMsgRe: /Состояние.*изменилось/,
  refreshRevBtn: "Обновить ревизию",
};

const {command, diagnostics, close} = await connectPage(portFile);

function cli(argv, payload) {
  return JSON.parse(execFileSync(python, [...cliArgs, ...argv], {
    encoding: "utf8",
    input: payload === undefined ? undefined : JSON.stringify(payload),
  }));
}

function mutateExternally() {
  const script = [
    "import sys; from second_brain.vault import api as v",
    "r = sys.argv[1]; rev = v.context_owner_view(r)['revision']",
    "v.context_owner_apply(r, {'action': 'configure', 'enabled': True, 'proposals': False}, rev)",
  ].join("; ");
  execFileSync(python, ["-c", script, vaultRoot], {encoding: "utf8"});
}

async function evaluate(expression) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression, returnByValue: true});
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

async function until(expression) {
  const end = Date.now() + 9000;
  do {
    if (await evaluate(expression)) return;
    await delay(35);
  } while (Date.now() < end);
  throw Error(expression + " · " + await evaluate("document.body.innerText.slice(-1400)") + diagnostics.join(" "));
}

const sel = s => `document.querySelector(${JSON.stringify(s)})`;

async function clickByText(containerSel, label) {
  await until(`[...document.querySelectorAll(${JSON.stringify(containerSel + " button")})].some(b => b.textContent.trim() === ${JSON.stringify(label)} && !b.disabled)`);
  await evaluate(`[...document.querySelectorAll(${JSON.stringify(containerSel + " button")})].find(b => b.textContent.trim() === ${JSON.stringify(label)} && !b.disabled).click()`);
}

async function clickTrusted(selector) {
  await until(`${sel(selector)} && !${sel(selector)}.disabled && ${sel(selector)}.getClientRects().length`);
  await evaluate(`${sel(selector)}.scrollIntoView({block: "center"})`);
  const point = await evaluate(`(() => { const r = ${sel(selector)}.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()`);
  for (const type of ["mousePressed", "mouseReleased"]) {
    await command("Input.dispatchMouseEvent", {type, ...point, button: "left", clickCount: 1});
  }
}

async function setField(name, value, container = "dialog.editor-dialog[open]") {
  const field = `${sel(container)}.querySelector('[name=' + ${JSON.stringify(name)} + ']')`;
  await until(`${field}?.getClientRects().length`);
  await evaluate(`(() => {
    const f = ${field};
    if (f.type === "checkbox") f.checked = Boolean(${JSON.stringify(value)});
    else f.value = ${JSON.stringify(value)};
    f.dispatchEvent(new Event("input", {bubbles: true}));
    f.dispatchEvent(new Event("change", {bubbles: true}));
  })()`);
}

async function sendKey(key, code, keyCode) {
  const down = key === "Enter"
    ? {type: "keyDown", key, code, windowsVirtualKeyCode: keyCode, text: "\r"}
    : {type: "rawKeyDown", key, code, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode};
  await command("Input.dispatchKeyEvent", down);
  await command("Input.dispatchKeyEvent", {type: "keyUp", key, code, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode});
}

async function viewport(width, height) {
  await command("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: 1, mobile: width <= 480});
  await assertViewportWidth(command, width);
}

const xssTitle = 'Релиз <img src=x onerror="window.__xss=1">';
const bodyV1 = 'Проверь блокеры.\n<img src=x onerror="window.__xss=2">';
const bodyV2 = 'Обновлённая методика v2.\n<img src=x onerror="window.__xss=4">';
const condV1 = 'Когда выпуск <img src=x onerror="window.__xss=3">';
const condV2 = 'Новое условие v2 (несохранённый ввод)';

try {
  await viewport(1280, 860);
  await command("Page.navigate", {url});
  await until(`document.querySelector('meta[name="brain-vault"]')?.dataset.owner === '1'`);
  await until(`document.documentElement.lang === ${JSON.stringify(lang)}`);
  await until(`${sel(".ctx-card-section")}?.textContent.includes(${JSON.stringify(L.emptyText)})`);

  // Narrow viewport empty state + keyboard Tab / Enter / Escape navigation.
  await viewport(360, 820);
  await evaluate(`[...document.querySelectorAll(".ctx-card-section button")].find(b => b.textContent.trim() === ${JSON.stringify(L.createSkillBtn)}).focus()`);
  await sendKey("Tab", "Tab", 9);
  assert.equal(await evaluate("document.activeElement?.textContent.trim()"), L.bindExistingBtn);
  await evaluate(`[...document.querySelectorAll(".ctx-card-section button")].find(b => b.textContent.trim() === ${JSON.stringify(L.createSkillBtn)}).focus()`);
  await sendKey("Enter", "Enter", 13);
  await until(`${sel("dialog.editor-dialog[open]")}`);
  await sendKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);
  await viewport(1280, 860);

  // 1. Create skill + binding (save_pair) on P with XSS payload and firstApproval warning.
  await clickByText(".ctx-card-section", L.createSkillBtn);
  await until(`${sel("dialog.editor-dialog[open] input[name=title]")}`);
  await setField("title", xssTitle);
  await setField("body", bodyV1);
  await setField("match", "when");
  await setField("condition", condV1);
  await setField("opAll", false);
  await setField("op_analyze", true);
  await evaluate(`${sel('[data-context-preview="save_pair"]')}.click()`);
  await until(`${sel("dialog.editor-dialog[open] .pref-preview .pref-caution")}`);
  assert.match(await evaluate(`${sel("dialog.editor-dialog[open] .pref-preview")}.textContent`), L.firstApprovalRe);
  assert.equal(await evaluate("document.querySelectorAll('dialog img').length"), 0);
  await clickTrusted('[data-context-apply="save_pair"]');
  await until(`!${sel("dialog.editor-dialog[open]")} && ${sel('.ctx-card-section tbody tr[data-status="active"]')}`);
  assert.equal(await evaluate("document.querySelectorAll('.ctx-card-section img').length"), 0);
  assert.equal(await evaluate("window.__xss"), undefined);

  // Check narrow screen with populated table.
  await viewport(360, 820);
  await viewport(1280, 860);

  // 2. Verify CLI candidates & resolve on P.
  const cands1 = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.P, operation: "analyze", audience: "owner", purpose: "owner",
  });
  assert.equal(cands1.status, "ok");
  assert.equal(cands1.candidates.length, 1);
  const [candP] = cands1.candidates;
  assert.equal(candP.version, 1);
  assert.equal(candP.title, xssTitle);
  assert.equal(candP.condition, condV1);
  const res1 = cli(["personalization", "context", "resolve", "--stdin"], {
    target: targets.P, operation: "analyze", audience: "owner", purpose: "owner",
    revision: cands1.revision, votes: {[candP.bindingId]: "yes"},
  });
  assert.equal(res1.status, "ok");
  assert.equal(res1.selected[0].body, bodyV1);

  // 3. Navigate to Q -> Bind existing skill without copying body.
  await evaluate(`location.hash = ${JSON.stringify("#record/" + ids.Q)}`);
  await until(`${sel(".ctx-card-section")}?.textContent.includes(${JSON.stringify(L.emptyText)})`);
  await clickByText(".ctx-card-section", L.bindExistingBtn);
  await until(`${sel("dialog.editor-dialog[open] select[name=skillId] option[value='" + candP.skillId + "']")}`);
  await setField("skillId", candP.skillId);
  await until(`${sel("dialog.editor-dialog[open] .ctx-skill-preview")}?.textContent.includes("Проверь блокеры.")`);
  await setField("match", "always");
  await setField("opAll", false);
  await setField("op_analyze", true);
  await evaluate(`${sel('[data-context-preview="save_binding"]')}.click()`);
  await until(`${sel('[data-context-apply="save_binding"]:not([disabled])')}`);
  await clickTrusted('[data-context-apply="save_binding"]');
  await until(`!${sel("dialog.editor-dialog[open]")} && ${sel('.ctx-card-section tbody tr[data-status="active"]')}`);
  const candsQ1 = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Q, operation: "analyze", audience: "owner", purpose: "owner",
  });
  assert.equal(candsQ1.candidates[0].skillId, candP.skillId);
  assert.equal(candsQ1.candidates[0].version, 1);

  // 4. Edit shared skill from #personalization?section=context (v1 -> v2) -> preview lists both P & Q -> both P & Q show v2.
  await evaluate(`location.hash = "#personalization?section=context"`);
  await until(`${sel('.ctx-panel .ctx-card[data-kind="context_skill"]')}`);
  await clickByText('.ctx-panel .ctx-card[data-kind="context_skill"]', L.editSkillBtn);
  await until(`${sel("dialog.editor-dialog[open] textarea[name=body]")}?.value.includes("Проверь блокеры.")`);
  await setField("body", bodyV2);
  await evaluate(`${sel('[data-context-preview="save_skill"]')}.click()`);
  await until(`${sel("dialog.editor-dialog[open] details.ctx-affected")}`);
  const affectedText = await evaluate(`${sel("dialog.editor-dialog[open] details.ctx-affected")}.textContent`);
  assert.ok(affectedText.includes(titles.P) && affectedText.includes(titles.Q), affectedText);
  await clickTrusted('[data-context-apply="save_skill"]');
  await until(`!${sel("dialog.editor-dialog[open]")} && ${sel('.ctx-panel .ctx-card[data-kind="context_skill"]')}?.textContent.includes("v2")`);

  await evaluate(`location.hash = ${JSON.stringify("#record/" + ids.Q)}`);
  await until(`${sel('.ctx-card-section tbody tr')}?.textContent.includes("v2")`);
  await evaluate(`location.hash = ${JSON.stringify("#record/" + ids.P)}`);
  await until(`${sel('.ctx-card-section tbody tr')}?.textContent.includes("v2")`);

  // 5. Edit binding condition on P -> trigger stale_revision -> preserve unsaved text -> refresh & apply.
  await clickByText(".ctx-card-section tbody", L.editBindingBtn);
  await until(`${sel("dialog.editor-dialog[open] input[name=condition]")}`);
  await setField("condition", condV2);
  await evaluate(`${sel('[data-context-preview="save_binding"]')}.click()`);
  await until(`${sel('[data-context-apply="save_binding"]:not([disabled])')}`);
  mutateExternally();
  await clickTrusted('[data-context-apply="save_binding"]');
  await until(`${sel("dialog.editor-dialog[open] .pref-preview .field-error")}`);
  assert.match(await evaluate(`${sel("dialog.editor-dialog[open] .pref-preview")}.textContent`), L.staleMsgRe);
  assert.equal(await evaluate(`${sel("dialog.editor-dialog[open] input[name=condition]")}.value`), condV2);
  await clickByText("dialog.editor-dialog[open] .pref-preview", L.refreshRevBtn);
  await until(`${sel("dialog.editor-dialog[open] .pref-preview p.muted")}`);
  await evaluate(`${sel('[data-context-preview="save_binding"]')}.click()`);
  await until(`${sel('[data-context-apply="save_binding"]:not([disabled])')}`);
  await clickTrusted('[data-context-apply="save_binding"]');
  await until(`!${sel("dialog.editor-dialog[open]")} && ${sel('.ctx-card-section tbody tr')}?.textContent.includes(${JSON.stringify(condV2)})`);

  const candsP2 = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.P, operation: "analyze", audience: "owner", purpose: "owner",
  });
  assert.equal(candsP2.candidates[0].version, 2);
  assert.equal(candsP2.candidates[0].condition, condV2);

  // 6. Run "Почему так?" simulation on P and verify parity with CLI resolve.
  await clickByText(".ctx-card-section", L.whyBtn);
  await until(`${sel('dialog.editor-dialog[open] select[data-vote-binding]')}`);
  await evaluate(`(() => {
    const s = ${sel('dialog.editor-dialog[open] select[data-vote-binding]')};
    s.value = "yes";
    s.dispatchEvent(new Event("change", {bubbles: true}));
  })()`);
  await clickByText("dialog.editor-dialog[open]", L.simulateBtn);
  await until(`${sel("dialog.editor-dialog[open] .ctx-sim-outcome pre.ctx-sim-body")}`);
  const simBody = await evaluate(`${sel("dialog.editor-dialog[open] .ctx-sim-outcome pre.ctx-sim-body")}.textContent`);
  const cliResolve2 = cli(["personalization", "context", "resolve", "--stdin"], {
    target: targets.P, operation: "analyze", audience: "owner", purpose: "owner",
    revision: candsP2.revision, votes: {[candP.bindingId]: "yes"},
  });
  assert.equal(simBody, cliResolve2.selected[0].body);
  assert.equal(simBody, bodyV2);
  await sendKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);

  // 7. Pause binding on P -> CLI candidates returns none.
  await clickByText(".ctx-card-section tbody", L.pauseBtn);
  await until(`${sel('[data-context-apply="pause"]:not([disabled])')}`);
  await clickTrusted('[data-context-apply="pause"]');
  await until(`!${sel("dialog.editor-dialog[open]")} && ${sel('.ctx-card-section tbody tr[data-status="paused"]')}`);
  const candsAfterPause = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.P, operation: "analyze", audience: "owner", purpose: "owner",
  });
  assert.equal(candsAfterPause.status, "none");
  assert.deepEqual(candsAfterPause.candidates, []);

  assert.equal(await evaluate("window.__xss"), undefined);
  const unexpected = diagnostics.filter(d => !d.includes("/api/personalization/context/apply") || !d.includes("409"));
  assert.deepEqual(unexpected, []);
  assert.equal(diagnostics.length, 1, diagnostics);
} finally {
  await close();
}
