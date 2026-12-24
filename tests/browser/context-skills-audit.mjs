import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {setTimeout as delay} from "node:timers/promises";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

const [portFile, url, rawFixture] = process.argv.slice(2);
const {lang, vaultRoot, ids, targets, pinnedSkillId, cli: [python, ...cliArgs]} = JSON.parse(rawFixture);

const L = lang === "en" ? {
  createSkillBtn: "Create skill",
  bindExistingBtn: "Bind existing",
  linkBtn: "Link",
  whyBtn: "Why this choice?",
  editSkillEverywhereBtn: "Edit skill everywhere",
  editBindingBtn: "Edit binding",
  forkBtn: "Fork",
  detailsBtn: "Details",
  forgetBtn: "Forget",
  showMoreBtn: "Show more",
  refreshRevBtn: "Refresh revision",
  fromVaultBtn: "From vault",
  simulateBtn: "Simulate selection",
  discardBtn: "Close without saving",
  notCreatedYet: /Not created yet/,
  forgetSnapshotsHeading: /Snapshots to delete/,
  forgetAnonHeading: /Anonymized snapshots of switched bindings/,
  forgetVersionsFive: /Version snapshots: 5/,
  conflictItemRe: /Field conflicts detected/,
} : {
  createSkillBtn: "Создать навык",
  bindExistingBtn: "Привязать существующий",
  linkBtn: "Привязать",
  whyBtn: "Почему так?",
  editSkillEverywhereBtn: "Изменить навык во всех местах",
  editBindingBtn: "Изменить связь",
  forkBtn: "Создать копию",
  detailsBtn: "Подробнее",
  forgetBtn: "Забыть",
  showMoreBtn: "Показать ещё",
  refreshRevBtn: "Обновить ревизию",
  fromVaultBtn: "Из хранилища",
  simulateBtn: "Смоделировать выбор",
  discardBtn: "Закрыть без сохранения",
  notCreatedYet: /Ещё не создано/,
  forgetSnapshotsHeading: /Удаляемые снимки/,
  forgetAnonHeading: /Обезличенные снимки переключённых привязок/,
  forgetVersionsFive: /Снимков версий: 5/,
  conflictItemRe: /Обнаружены расхождения по полям/,
};

const {command, diagnostics, close} = await connectPage(portFile);

const cli = (argv, payload) => JSON.parse(execFileSync(python, [...cliArgs, ...argv], {
  encoding: "utf8",
  input: payload === undefined ? undefined : JSON.stringify(payload),
}));

const evaluate = async expr => {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression: expr, returnByValue: true});
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
};

async function until(expr) {
  const end = Date.now() + 9000;
  do {
    if (await evaluate(expr)) return;
    await delay(35);
  } while (Date.now() < end);
  throw Error(expr + " · " + await evaluate("document.body.innerText.slice(-1400)") + diagnostics.join(" "));
}

const sel = s => `document.querySelector(${JSON.stringify(s)})`;

async function clickByText(containerSel, label) {
  await until(`[...document.querySelectorAll(${JSON.stringify(containerSel + " button")})].some(b => b.textContent.trim() === ${JSON.stringify(label)} && !b.disabled)`);
  await evaluate(`[...document.querySelectorAll(${JSON.stringify(containerSel + " button")})].find(b => b.textContent.trim() === ${JSON.stringify(label)} && !b.disabled).click()`);
}

async function clickTrusted(selector) {
  await until(`${sel(selector)} && !${sel(selector)}.disabled && ${sel(selector)}.getClientRects().length`);
  await evaluate(`${sel(selector)}.scrollIntoView({block: "center"})`);
  const pt = await evaluate(`(() => { const r = ${sel(selector)}.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()`);
  for (const type of ["mousePressed", "mouseReleased"]) {
    await command("Input.dispatchMouseEvent", {type, ...pt, button: "left", clickCount: 1});
  }
}

async function clickPreview(mode) {
  const s = `dialog.editor-dialog[open] [data-context-preview="${mode}"]:not([disabled])`;
  await until(`${sel(s)}`);
  await evaluate(`${sel(s)}.click()`);
}

async function confirmDialog(mode) {
  await until(`${sel(`[data-context-apply="${mode}"]:not([disabled])`)}`);
  await clickTrusted(`[data-context-apply="${mode}"]`);
  await until(`!${sel("dialog.editor-dialog[open]")}`);
}

async function setField(name, value, container = "dialog.editor-dialog[open]") {
  const field = `${sel(container)}?.querySelector('[name=' + ${JSON.stringify(name)} + ']')`;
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

async function goHash(hash) {
  await evaluate(`location.hash = ${JSON.stringify(hash)}`);
  await until(`location.hash === ${JSON.stringify(hash)} && !document.querySelector('#content[aria-busy="true"]')`);
}

function assertCliCheckOk() {
  assert.equal(cli(["personalization", "context", "check", "--stdin"], {}).status, "ok");
}

function mutateBindingExternally(bindingId, skillId) {
  const script = [
    "import json, sys; from second_brain.vault import api as v",
    "r, bid, sid, tgt = sys.argv[1], sys.argv[2], sys.argv[3], json.loads(sys.argv[4])",
    "rev = v.context_owner_view(r)['revision']",
    "v.context_owner_apply(r, {'action': 'save_binding', 'binding': {'id': bid, 'skillId': sid, 'target': tgt, 'coverage': 'self', 'operations': ['analyze'], 'purpose': 'deliverable', 'match': 'when', 'condition': 'Initial cond Q', 'order': 77}}, rev)",
  ].join("; ");
  execFileSync(python, ["-c", script, vaultRoot, bindingId, skillId, JSON.stringify(targets.Q)], {encoding: "utf8"});
}

function mutateSkillExternally(skillId, title, body) {
  const script = [
    "import sys; from second_brain.vault import api as v",
    "r, sid, title, body = sys.argv[1:5]",
    "rev = v.context_owner_view(r)['revision']",
    "v.context_owner_apply(r, {'action': 'save_skill', 'skill': {'id': sid, 'title': title, 'body': body}}, rev)",
  ].join("; ");
  execFileSync(python, ["-c", script, vaultRoot, skillId, title, body], {encoding: "utf8"});
}

const longTailMarker = "UNTRUNCATED_AUDIT_TAIL";
const longBodyP = ("Audit instruction line. ".repeat(18)) + longTailMarker;

try {
  await viewport(1280, 860);
  await command("Page.navigate", {url});
  await until(`document.querySelector('meta[name="brain-vault"]')?.dataset.owner === '1'`);
  await until(`document.documentElement.lang === ${JSON.stringify(lang)}`);
  await until(`${sel(".ctx-card-section")}`);
  await viewport(360, 820);

  // Keyboard Tab -> Enter -> Escape navigation at narrow width
  await evaluate(`[...document.querySelectorAll(".ctx-card-section button")].find(b => b.textContent.trim() === ${JSON.stringify(L.createSkillBtn)}).focus()`);
  await sendKey("Tab", "Tab", 9);
  assert.equal(await evaluate("document.activeElement?.textContent.trim()"), L.bindExistingBtn);
  await evaluate(`[...document.querySelectorAll(".ctx-card-section button")].find(b => b.textContent.trim() === ${JSON.stringify(L.createSkillBtn)}).focus()`);
  await sendKey("Enter", "Enter", 13);
  await until(`${sel("dialog.editor-dialog[open]")}`);
  await sendKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);
  await viewport(1280, 860);

  // 1. D04 + D06: save_pair on P -> edit invalidates preview -> full untruncated comparison -> CLI check & resolve
  await clickByText(".ctx-card-section", L.createSkillBtn);
  await until(`${sel('dialog.editor-dialog[open] input[name="title"]')}`);
  await setField("title", "Audit Skill P");
  await setField("body", longBodyP);
  await setField("match", "when");
  await setField("condition", "When release audit");
  await setField("opAll", false);
  await setField("op_analyze", true);
  await clickPreview("save_pair");
  await until(`${sel('[data-context-apply="save_pair"]:not([disabled])')}`);

  await setField("body", longBodyP + "!");
  assert.equal(await evaluate(`${sel('[data-context-apply="save_pair"]')}.disabled`), true);
  await setField("body", longBodyP);
  await clickPreview("save_pair");
  await until(`${sel("dialog.editor-dialog[open] .ctx-comparison")}`);
  const cmpP = await evaluate(`${sel("dialog.editor-dialog[open] .ctx-comparison")}.textContent`);
  assert.ok(cmpP.includes(longTailMarker), cmpP);
  assert.match(cmpP, L.notCreatedYet);
  await confirmDialog("save_pair");
  await until(`${sel('.ctx-card-section tbody tr[data-status="active"]')}`);
  assertCliCheckOk();
  const cP = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.P, operation: "analyze", audience: "owner", purpose: "owner",
  });
  const rP = cli(["personalization", "context", "resolve", "--stdin"], {
    target: targets.P, operation: "analyze", audience: "owner", purpose: "owner",
    revision: cP.revision, votes: {[cP.candidates[0].bindingId]: "yes"},
  });
  assert.ok(rP.selected[0].body.includes(longTailMarker));

  // 2. D07 & D13: save_binding on Q -> empty option disables preview -> Show more pagination -> Enter search -> detail wait
  await goHash(`#record/${ids.Q}`);
  await until(`${sel(".ctx-card-section")}`);
  await clickByText(".ctx-card-section", L.bindExistingBtn);
  await until(`${sel('dialog.editor-dialog[open] select[name="skillId"] option')}`);
  await until(`${sel('dialog.editor-dialog[open] select[name="skillId"]')}.options.length >= 2`);
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] select[name="skillId"]')}.value`), "");
  assert.equal(await evaluate(`${sel('[data-context-preview="save_binding"]')}.disabled`), true);

  // Pagination button visible with 55+ skills (>50 page)
  await until(`[...document.querySelectorAll("dialog.editor-dialog[open] button")].some(b => b.textContent.trim() === ${JSON.stringify(L.showMoreBtn)} && !b.hidden)`);
  const countBeforeMore = await evaluate(`${sel('dialog.editor-dialog[open] select[name="skillId"]')}.options.length`);
  await clickByText("dialog.editor-dialog[open]", L.showMoreBtn);
  await until(`${sel('dialog.editor-dialog[open] select[name="skillId"]')}.options.length > ${countBeforeMore}`);

  // Server search with Enter finds Pinned Archive Skill
  await setField("skillSearch", "Pinned Archive Skill");
  await evaluate(`${sel('dialog.editor-dialog[open] input[name="skillSearch"]')}.focus()`);
  await sendKey("Enter", "Enter", 13);
  await until(`${sel(`dialog.editor-dialog[open] select[name="skillId"] option[value="${pinnedSkillId}"]`)}`);
  await setField("skillId", pinnedSkillId);
  await until(`${sel("dialog.editor-dialog[open] .ctx-skill-preview")}?.textContent.includes("PINNED_BODY_MARKER")`);
  await setField("match", "when");
  await setField("condition", "Initial cond Q");
  await setField("opAll", false);
  await setField("op_analyze", true);
  await clickPreview("save_binding");
  await until(`${sel("dialog.editor-dialog[open] .ctx-comparison")}`);
  assert.match(await evaluate(`${sel("dialog.editor-dialog[open] .ctx-comparison")}.textContent`), L.notCreatedYet);
  await confirmDialog("save_binding");
  await until(`${sel('.ctx-card-section tbody tr[data-status="active"]')}`);
  assertCliCheckOk();

  const cQ1 = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Q, operation: "analyze", audience: "owner", purpose: "owner",
  });
  const qBindingId = cQ1.candidates[0].bindingId;
  assert.equal(cQ1.candidates[0].skillId, pinnedSkillId);

  // 3. D05 three-way auto-merge on save_binding
  await clickByText(".ctx-card-section tbody", L.editBindingBtn);
  await until(`${sel('dialog.editor-dialog[open] input[name="condition"]')}`);
  await setField("condition", "Local cond D05");
  await clickPreview("save_binding");
  await until(`${sel('[data-context-apply="save_binding"]:not([disabled])')}`);
  mutateBindingExternally(qBindingId, pinnedSkillId);
  await clickTrusted('[data-context-apply="save_binding"]');
  await until(`${sel("dialog.editor-dialog[open] .pref-preview .field-error")}`);
  await clickByText("dialog.editor-dialog[open] .pref-preview", L.refreshRevBtn);
  await until(`${sel('dialog.editor-dialog[open] select[name="purpose"]')}.value === "deliverable"`);
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] input[name="order"]')}.value`), "77");
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] input[name="condition"]')}.value`), "Local cond D05");
  await clickPreview("save_binding");
  await confirmDialog("save_binding");
  assertCliCheckOk();
  const cQ2 = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Q, operation: "analyze", audience: "owner", purpose: "deliverable",
  });
  assert.equal(cQ2.candidates[0].condition, "Local cond D05");
  assert.equal(cQ2.candidates[0].order, 77);

  // 4. D05 per-field conflict resolution on save_skill
  await clickByText(".ctx-card-section tbody", L.editSkillEverywhereBtn);
  await until(`${sel('dialog.editor-dialog[open] [data-context-preview="save_skill"]:not([disabled])')}`);
  await setField("body", "LOCAL_CONFLICT_BODY");
  await clickPreview("save_skill");
  await until(`${sel('[data-context-apply="save_skill"]:not([disabled])')}`);
  mutateSkillExternally(pinnedSkillId, "Pinned Archive Skill", "SERVER_CONFLICT_BODY");
  await clickTrusted('[data-context-apply="save_skill"]');
  await until(`${sel("dialog.editor-dialog[open] .pref-preview .field-error")}`);
  await clickByText("dialog.editor-dialog[open] .pref-preview", L.refreshRevBtn);
  await until(`${sel('dialog.editor-dialog[open] .ctx-conflict-item[data-conflict-field="body"]')}`);
  assert.match(await evaluate(`${sel("dialog.editor-dialog[open] .pref-preview")}.textContent`), L.conflictItemRe);
  await clickByText('dialog.editor-dialog[open] .ctx-conflict-item[data-conflict-field="body"]', L.fromVaultBtn);
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] textarea[name="body"]')}.value`), "SERVER_CONFLICT_BODY");
  await clickPreview("save_skill");
  await confirmDialog("save_skill");
  assertCliCheckOk();
  const cQ3 = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Q, operation: "analyze", audience: "owner", purpose: "deliverable",
  });
  const rQ2 = cli(["personalization", "context", "resolve", "--stdin"], {
    target: targets.Q, operation: "analyze", audience: "owner", purpose: "deliverable",
    revision: cQ3.revision, votes: {[qBindingId]: "yes"},
  });
  assert.equal(rQ2.selected[0].body, "SERVER_CONFLICT_BODY");

  // 5. D14: context-simulate switch + parity + Escape, and fork Q's binding for D03
  await clickByText(".ctx-card-section", L.whyBtn);
  await until(`${sel('dialog.editor-dialog[open] select[name="simOperation"]')}`);
  await setField("simOperation", "answer");
  await until(`${sel('dialog.editor-dialog[open] .ctx-sim-outcome')}`);
  await setField("simOperation", "analyze");
  await setField("simPurpose", "deliverable");
  await until(`${sel('dialog.editor-dialog[open] select[data-vote-binding]')}`);
  await clickByText("dialog.editor-dialog[open]", L.simulateBtn);
  await until(`${sel("dialog.editor-dialog[open] .ctx-sim-outcome pre.ctx-sim-body")}`);
  assert.equal(await evaluate(`${sel("dialog.editor-dialog[open] .ctx-sim-outcome pre.ctx-sim-body")}.textContent`), "SERVER_CONFLICT_BODY");
  await sendKey("Escape", "Escape", 27);
  await until(`${sel("dialog.editor-discard[open]")}`);
  await clickByText("dialog.editor-discard[open]", L.discardBtn);
  await until(`!${sel("dialog.editor-dialog[open]")}`);

  await clickByText(".ctx-card-section tbody", L.forkBtn);
  await until(`${sel('dialog.editor-dialog[open] [data-context-preview="fork"]:not([disabled])')}`);
  await setField("title", "Forked Audit Skill");
  await setField("body", "Forked body only for Q");
  await clickPreview("fork");
  await confirmDialog("fork");
  await until(`${sel(".ctx-card-section tbody tr")}?.textContent.includes("Forked Audit Skill")`);
  assertCliCheckOk();

  // 6. D07 initialSkillId pinning + D14 detail Escape without discard + D03 forgetPlan anonymizedSnapshots in #personalization
  await goHash("#personalization?section=context");
  await until(`${sel(".ctx-panel")}`);
  await viewport(360, 820);
  await viewport(1280, 860);

  await setField("ctxQuery", "Pinned Archive Skill", ".ctx-panel");
  await evaluate(`${sel('.ctx-panel input[name="ctxQuery"]')}.focus()`);
  await sendKey("Enter", "Enter", 13);
  await until(`${sel(`.ctx-panel .ctx-card[data-id="${pinnedSkillId}"]`)}`);

  // Pinning initialSkillId even though skill is beyond page 1
  await clickByText(`.ctx-card[data-id="${pinnedSkillId}"]`, L.linkBtn);
  await until(`${sel(`dialog.editor-dialog[open] select[name="skillId"] option[value="${pinnedSkillId}"]`)}`);
  await until(`${sel("dialog.editor-dialog[open] .ctx-skill-preview")}?.textContent.includes("SERVER_CONFLICT_BODY")`);
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] select[name="skillId"]')}.value`), pinnedSkillId);
  await sendKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);

  // D14: context-detail version switch + Escape closes immediately (isDirty: () => false)
  await clickByText(`.ctx-card[data-id="${pinnedSkillId}"]`, L.detailsBtn);
  await until(`${sel('dialog.editor-dialog[open] select[name="detailVersion"]')}`);
  await setField("detailVersion", "1");
  await until(`${sel("dialog.editor-dialog[open] .ctx-diff")}`);
  await sendKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);
  assert.equal(await evaluate(`${sel("dialog.editor-discard")}`), null);

  // D03: Forget original skill -> renders deletedSnapshots & anonymizedSnapshots (v1, v2) and exact versionsCount=4
  await clickByText(`.ctx-card[data-id="${pinnedSkillId}"]`, L.forgetBtn);
  await until(`${sel("dialog.editor-dialog[open] .pref-preview .pref-example")}`);
  const fpText = await evaluate(`${sel("dialog.editor-dialog[open] .pref-preview .pref-example")}.textContent`);
  assert.match(fpText, L.forgetSnapshotsHeading);
  assert.match(fpText, L.forgetAnonHeading);
  assert.match(fpText, L.forgetVersionsFive);
  assert.match(fpText, /v1, v2, v3/);
  await confirmDialog("forget");
  await until(`!${sel(`.ctx-card[data-id="${pinnedSkillId}"]`)}`);
  assertCliCheckOk();

  const cQFinal = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.Q, operation: "analyze", audience: "owner", purpose: "deliverable",
  });
  const rQFinal = cli(["personalization", "context", "resolve", "--stdin"], {
    target: targets.Q, operation: "analyze", audience: "owner", purpose: "deliverable",
    revision: cQFinal.revision, votes: {[cQFinal.candidates[0].bindingId]: "yes"},
  });
  assert.equal(rQFinal.selected[0].body, "Forked body only for Q");

  const unexpected = diagnostics.filter(d => !d.includes("/api/personalization/context/apply") || !d.includes("409"));
  assert.deepEqual(unexpected, [], diagnostics);
  assert.equal(diagnostics.length, 2, diagnostics);
} finally {
  await close();
}
