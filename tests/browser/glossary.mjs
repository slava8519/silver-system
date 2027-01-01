import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFile, writeFile} from "node:fs/promises";
import path from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

const [portFile, url, rawFixture] = process.argv.slice(2);
const {suite = "lifecycle", vaultRoot, rgId, dirs, cli: [python, ...cliArgs]} = JSON.parse(rawFixture);
const {command, diagnostics, close} = await connectPage(portFile);

const cli = (argv, payload) => JSON.parse(execFileSync(python, [...cliArgs, ...argv], {
  encoding: "utf8",
  input: payload === undefined ? undefined : JSON.stringify(payload),
}));

const evaluate = async expr => {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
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

async function pressKey(key, code, keyCode) {
  await command("Input.dispatchKeyEvent", {type: "rawKeyDown", key, code, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode});
  await command("Input.dispatchKeyEvent", {type: "keyUp", key, code, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode});
}

async function clickTrusted(selector) {
  await until(`${sel(selector)} && !${sel(selector)}.disabled && ${sel(selector)}.getClientRects().length`);
  await evaluate(`${sel(selector)}.scrollIntoView({block: "center"})`);
  const pt = await evaluate(`(() => { const r = ${sel(selector)}.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()`);
  for (const type of ["mousePressed", "mouseReleased"]) {
    await command("Input.dispatchMouseEvent", {type, ...pt, button: "left", clickCount: 1});
  }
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

async function goHash(hash) {
  await evaluate(`location.hash = ${JSON.stringify(hash)}`);
  await until(`!document.querySelector('#content[aria-busy="true"]')`);
}

async function previewAndApply(mode) {
  const prevSel = `dialog.editor-dialog[open] [data-gl-preview="${mode}"]:not([disabled])`;
  if (await evaluate(`Boolean(${sel(prevSel)})`)) await evaluate(`${sel(prevSel)}.click()`);
  await until(`${sel(`[data-gl-apply="${mode}"]:not([disabled])`)}`);
  await clickTrusted(`[data-gl-apply="${mode}"]`);
  await until(`!${sel("dialog.editor-dialog[open]")}`);
}

function proposeTermViaCli(change) {
  const prev = cli(["glossary", "preview", "--stdin"], {audience: "owner", change});
  assert.equal(prev.status, "preview");
  return cli(["glossary", "propose", "--stdin"], {
    audience: "owner", change, revision: prev.revision, requestId: crypto.randomUUID(),
  });
}

async function tab2Apply(payload) {
  const res = await evaluate(`(async () => {
    const binding = document.querySelector('meta[name="brain-vault"]')?.getAttribute("content") || "";
    const headers = {"Content-Type": "application/json", "X-Brain-Language": "ru"};
    if (binding) headers["X-Brain-Vault"] = binding;
    const view = await (await fetch("/api/glossary/view", {method: "POST", headers, body: JSON.stringify({limit: 1})})).json();
    const prev = await (await fetch("/api/glossary/preview", {method: "POST", headers, body: JSON.stringify({payload: ${JSON.stringify(payload)}, revision: view.revision})})).json();
    return await (await fetch("/api/glossary/apply", {method: "POST", headers, body: JSON.stringify({payload: ${JSON.stringify(payload)}, revision: prev.revision, token: prev.token})})).json();
  })()`);
  assert.equal(res.changed, true);
  return res;
}

async function runLifecycleSuite() {
  await command("Emulation.setDeviceMetricsOverride", {width: 1280, height: 860, deviceScaleFactor: 1, mobile: false});
  await command("Page.navigate", {url});
  await until(`document.querySelector('meta[name="brain-vault"]')?.dataset.owner === '1'`);
  await until(`${sel(".work-title")}?.textContent === "Навыки и словарь"`);
  assert.equal(await evaluate(`${sel('.ctx-section-nav [aria-current]')}.dataset.ctxSection`), "context");

  await clickTrusted('.ctx-section-nav [data-ctx-section="glossary"]');
  await until(`${sel(".gl-panel")} && location.hash === "#personalization?section=glossary"`);
  await until(`${sel(".gl-legacy-banner")}?.textContent.includes("устаревшие файлы P5")`);

  await clickTrusted('[data-gl-action="create"]');
  await setField("term", "Release Gate");
  await setField("aliases", "релиз гейт\nгейт релиза\nРГ\nрелизный гейт\nrg-gate");
  await setField("definition", "Контрольная точка готовности перед выкладкой в прод.");
  await setField("outputForm", "Release Gate");
  await setField("sources", "Notes/ADR-005.md");
  await previewAndApply("create");
  await until(`${sel(".gl-table tbody tr")}?.textContent.includes("Release Gate")`);
  assert.equal(await evaluate(`${sel(".gl-chip-more")}.textContent`), "+ещё 1");
  await clickTrusted(".gl-chip-more");
  await until(`${sel(".gl-table tbody tr")}.textContent.includes("rg-gate")`);

  let lk = cli(["glossary", "lookup", "--stdin"], {terms: ["РГ", "релиз гейт"]});
  assert.equal(lk.status, "ok");
  assert.equal(lk.dataOnly, true);
  assert.equal(lk.matches.length, 2);
  assert.equal(lk.matches[0].term, "Release Gate");

  await clickTrusted('[data-gl-action="create"]');
  await setField("term", "ТТ");
  await setField("scope", `direction:${dirs.life}`);
  await setField("aliases", "трекер тренировок");
  await setField("definition", "Домашний дневник пробежек и пульса.");
  await previewAndApply("create");
  await until(`document.querySelectorAll('.gl-table tbody tr').length === 2`);

  await setField("glQuery", "трекер тренировок", ".gl-panel");
  await until(`document.querySelectorAll('.gl-table tbody tr').length === 1 && ${sel(".gl-table tbody tr")}.textContent.includes("ТТ")`);
  await clickTrusted(".gl-filters .text-link");
  await until(`document.querySelectorAll('.gl-table tbody tr').length === 2`);

  await clickTrusted('[data-gl-action="lookup"]');
  await setField("lookupTerm", "РГ");
  await clickTrusted('[data-gl-lookup-submit="1"]');
  await until(`${sel(".gl-lookup-results")}?.textContent.includes("Release Gate")`);
  assert.match(await evaluate(`${sel(".gl-lookup-results")}.textContent`), /совпало по алиасу/);
  await pressKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);

  proposeTermViaCli({
    action: "save_term", term: "Изо Е Супер", aliases: ["изо е", "Iso E"],
    definition: "", outputForm: "Iso E Super", question: "Уточнить дозировку в формуле",
    scope: "direction", scopeId: dirs.perf, sources: ["Notes/M1.md", "Notes/M2.md"],
  });
  proposeTermViaCli({
    action: "save_term", term: "РГ-дубль", aliases: ["гейт прогонов"],
    definition: "", question: "Отдельный термин или алиас?", scope: "vault",
    sources: ["Notes/M1.md", "Notes/M2.md"],
  });

  await clickTrusted('[data-gl-action="lookup"]');
  await setField("lookupTerm", "изо е");
  await setField("directionId", dirs.perf);
  await clickTrusted('[data-gl-lookup-submit="1"]');
  await until(`${sel(".gl-lookup-results")}?.textContent.includes("Кандидат на уточнении")`);
  await pressKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);

  await goHash("#inbox?view=questions");
  await until(`document.querySelectorAll('.gl-proposal-card').length === 2`);
  assert.match(await evaluate(`${sel(".pref-library h2")}.textContent`), /Предложения: навыки и словарь/);

  await goHash("#glossary");
  await until(`${sel(".gl-panel")} && location.hash === "#personalization?section=glossary"`);
  await clickTrusted('[data-gl-tab="proposed"]');
  await until(`${sel('[data-gl-tab="proposed"][aria-current="page"]')} && document.querySelectorAll('.gl-table tbody tr').length === 2`);

  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('Изо Е Супер')).querySelector('[data-gl-row-action="accept"]').click()`);
  await setField("definition", "Синтетический древесно-амбровый компонент.");
  await previewAndApply("accept");
  await until(`document.querySelectorAll('.gl-table tbody tr').length === 1`);
  const lkIso = cli(["glossary", "lookup", "--stdin"], {terms: ["изо е"], directionId: dirs.perf});
  assert.equal(lkIso.matches[0].status, "active");
  assert.equal(lkIso.matches[0].outputForm, "Iso E Super");

  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('РГ-дубль')).querySelector('[data-gl-row-action="merge_alias"]').click()`);
  await until(`${sel('dialog.editor-dialog[open] select[name="targetTermId"] option')}`);
  const rgOpt = await evaluate(`[...document.querySelectorAll('dialog select[name="targetTermId"] option')].find(o => o.textContent.includes('Release Gate')).value`);
  await setField("targetTermId", rgOpt);
  await previewAndApply("merge_alias");
  await until(`${sel('.gl-table-wrap .empty-state')}`);
  const lkMerged = cli(["glossary", "lookup", "--stdin"], {terms: ["гейт прогонов", "РГ-дубль"]});
  assert.equal(lkMerged.matches.length, 2);
  assert.equal(lkMerged.matches[0].term, "Release Gate");
  assert.equal(lkMerged.matches[1].matchedBy, "alias");

  await clickTrusted('[data-gl-tab="active"]');
  await until(`${sel('[data-gl-tab="active"][aria-current="page"]')} && document.querySelectorAll('.gl-table tbody tr').length === 3`);
  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('ТТ')).querySelector('[data-gl-row-action="archive"]').click()`);
  await previewAndApply("archive");
  await until(`document.querySelectorAll('.gl-table tbody tr').length === 2`);
  assert.equal(cli(["glossary", "lookup", "--stdin"], {terms: ["ТТ"], directionId: dirs.life}).unknown[0], "ТТ");

  await clickTrusted('[data-gl-tab="archived"]');
  await until(`${sel('[data-gl-tab="archived"][aria-current="page"]')} && [...document.querySelectorAll('.gl-table tbody tr')].some(r => r.textContent.includes('ТТ'))`);
  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('ТТ')).querySelector('[data-gl-row-action="restore"]').click()`);
  await previewAndApply("restore");
  assert.equal(cli(["glossary", "lookup", "--stdin"], {terms: ["ТТ"], directionId: dirs.life}).matches[0].status, "active");

  await clickTrusted('[data-gl-tab="active"]');
  await until(`${sel('[data-gl-tab="active"][aria-current="page"]')} && document.querySelectorAll('.gl-table tbody tr').length === 3`);
  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('ТТ')).querySelector('[data-gl-row-action="forget"]').click()`);
  await previewAndApply("forget");
  await until(`document.querySelectorAll('.gl-table tbody tr').length === 2`);
  const chk = cli(["glossary", "check"]);
  assert.equal(chk.status, "ok");
  assert.equal(chk.counts.active, 2);

  const enUrl = new URL("/en/#glossary", url).href;
  await command("Page.navigate", {url: enUrl});
  await until(`${sel(".work-title")}?.textContent === "Skills & Glossary" && ${sel(".gl-table tbody tr")}`);
  assert.equal(await evaluate(`${sel('[data-page="personalization"]')}.textContent.trim()`), "Skills & Glossary");
  const uiChromeText = await evaluate(`[
    ${sel(".gl-panel .pref-bar")}.innerText, ${sel(".gl-switches")}.innerText,
    ${sel('input[name="glQuery"]')}.placeholder, ${sel('select[name="glScope"] option[value=""]')}.textContent,
    ${sel('select[name="glScope"] option[value="vault"]')}.textContent,
    ...[...document.querySelectorAll('select[name="glScope"] optgroup')].map(g => g.label),
    ${sel(".gl-filters .text-link")}.textContent, ${sel(".gl-panel .pref-tabs")}.innerText,
  ].join(" ")`);
  assert.doesNotMatch(uiChromeText, /[а-яё]/i);

  await command("Emulation.setDeviceMetricsOverride", {width: 320, height: 760, deviceScaleFactor: 1, mobile: true});
  await command("Page.bringToFront");
  await assertViewportWidth(command, 320);

  await clickTrusted('[data-gl-action="lookup"]');
  await until(`${sel('dialog.editor-dialog[open] input[name="lookupTerm"]')}`);
  await pressKey("Tab", "Tab", 9);
  assert.ok(await evaluate(`document.querySelector('dialog.editor-dialog[open]').contains(document.activeElement)`));
  await pressKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);
}

async function runRemediationSuite() {
  await command("Emulation.setDeviceMetricsOverride", {width: 1280, height: 860, deviceScaleFactor: 1, mobile: false});
  await command("Page.navigate", {url});
  await until(`document.querySelector('meta[name="brain-vault"]')?.dataset.owner === '1'`);

  // 1. GL-A14 (1-term vault immediate button unlock without extra input events)
  await goHash("#glossary");
  await until(`${sel(".gl-panel")}`);
  await clickTrusted('[data-gl-tab="proposed"]');
  await until(`document.querySelectorAll('.gl-table tbody tr').length === 2`);
  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('Канарейка')).querySelector('[data-gl-row-action="merge_alias"]').click()`);
  await until(`${sel('dialog.editor-dialog[open] [data-gl-preview="merge_alias"]:not([disabled])')}`);
  await pressKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);

  // 2. GL-A08: Accept directional candidate preserving direction, and switching another to vault
  await goHash("#inbox?view=questions");
  await until(`document.querySelectorAll('.gl-proposal-card').length === 2`);
  await evaluate(`[...document.querySelectorAll('.gl-proposal-card')].find(c => c.textContent.includes('Канарейка')).querySelector('.button-primary').click()`);
  await until(`${sel('dialog.editor-dialog[open] select[name="scope"]')}`);
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] select[name="scope"]')}.value`), `direction:${dirs.it}`);
  await setField("definition", "Постепенный релиз по процентам.");
  await previewAndApply("accept");
  await until(`document.querySelectorAll('.gl-proposal-card').length === 1`);
  const lkCanary = cli(["glossary", "lookup", "--stdin"], {terms: ["Канарейка"], directionId: dirs.it});
  assert.equal(lkCanary.matches[0].scope, "direction");
  assert.equal(lkCanary.matches[0].scopeId, dirs.it);

  await evaluate(`[...document.querySelectorAll('.gl-proposal-card')].find(c => c.textContent.includes('МаленькийГейт')).querySelector('.button-primary').click()`);
  await setField("scope", "vault");
  await setField("definition", "Общий малый гейт.");
  await previewAndApply("accept");
  await until(`document.querySelectorAll('.gl-proposal-card').length === 0`);
  const lkSmall = cli(["glossary", "lookup", "--stdin"], {terms: ["МаленькийГейт"]});
  assert.equal(lkSmall.matches[0].scope, "vault");
  assert.equal(lkSmall.matches[0].scopeId, null);

  // 3. GL-A03: Concurrent 2-session edit -> auto-merge + fresh row closure on close + colliding conflict choice
  await goHash("#glossary");
  await until(`[...document.querySelectorAll('.gl-table tbody tr')].some(r => r.textContent.includes('Release Gate'))`);
  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('Release Gate')).querySelector('[data-gl-row-action="edit"]').click()`);
  await setField("definition", "Локальное определение Tab 1");

  await tab2Apply({
    action: "save", id: rgId, term: "Release Gate", aliases: ["РГ"],
    definition: "Контрольная точка перед выкладкой.",
    outputForm: "Release Gate (RG)", sources: ["Notes/Tab2.md"], scope: "vault", scopeId: null,
  });

  await clickTrusted('[data-gl-preview="edit"]');
  await until(`${sel("dialog.editor-dialog[open] .pref-preview button")}`);
  await clickTrusted("dialog.editor-dialog[open] .pref-preview button");
  await until(`${sel('dialog.editor-dialog[open] input[name="outputForm"]')}.value === "Release Gate (RG)"`);
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] textarea[name="sources"]')}.value`), "Notes/Tab2.md");
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] textarea[name="definition"]')}.value`), "Локальное определение Tab 1");

  // Close without saving -> table row closure must refresh cleanly!
  await clickTrusted("dialog.editor-dialog[open] .work-tools .button-secondary");
  await until(`${sel("dialog.editor-discard[open]")}`);
  await evaluate(`[...document.querySelectorAll('dialog.editor-discard button')][1].click()`);
  await until(`!${sel("dialog.editor-dialog[open]")}`);
  await until(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('Release Gate')).textContent.includes('Notes/Tab2.md')`);

  // Reopen & collide on definition
  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('Release Gate')).querySelector('[data-gl-row-action="edit"]').click()`);
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] input[name="outputForm"]')}.value`), "Release Gate (RG)");
  await setField("definition", "Вариант Tab 1");
  await tab2Apply({
    action: "save", id: rgId, term: "Release Gate", aliases: ["РГ"],
    definition: "Вариант Tab 2", outputForm: "Release Gate (RG)", sources: ["Notes/Tab2.md"], scope: "vault", scopeId: null,
  });
  await clickTrusted('[data-gl-preview="edit"]');
  await until(`${sel("dialog.editor-dialog[open] .pref-preview button")}`);
  await clickTrusted("dialog.editor-dialog[open] .pref-preview button");
  await until(`${sel('[data-gl-conflict-field="definition"]')}`);
  await clickTrusted('[data-gl-conflict-field="definition"] .ctx-conflict-choices button:nth-child(2)');
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] textarea[name="definition"]')}.value`), "Вариант Tab 2");
  await previewAndApply("edit");

  // 4. GL-A10 + GL-A14 (101 active + 20 save_term + 1 add_alias) + GL-A01 forgetPlan
  execFileSync(python, ["-c", `
import sys, uuid
from second_brain.vault import api as v
root, rg_id = sys.argv[1], sys.argv[2]
rev = v.glossary_owner_view(root)["revision"]
for i in range(1, 100):
    rev = v.glossary_owner_apply(root, {"action": "save", "term": f"Термин-{i:03d}", "aliases": [], "definition": "Определение.", "scope": "vault"}, rev)["revision"]
rev = v.glossary_owner_apply(root, {"action": "save", "term": "Z-Target-101", "aliases": [], "definition": "Цель 101.", "scope": "vault"}, rev)["revision"]
for i in range(1, 21):
    ch = {"action": "save_term", "term": f"Кандидат-{i:02d}", "aliases": [], "definition": "", "question": "Уточнить?", "scope": "vault", "sources": ["Notes/M1.md", "Notes/M2.md"]}
    pr = v.glossary_preview(root, {"audience": "owner", "change": ch})
    v.glossary_propose(root, {"audience": "owner", "revision": pr["revision"], "requestId": str(uuid.uuid4()), "change": ch})
ch_al = {"action": "add_alias", "targetTermId": rg_id, "aliases": ["RG-21"], "question": "Добавить RG-21?", "sources": ["Notes/M.md"]}
pr_al = v.glossary_preview(root, {"audience": "owner", "change": ch_al})
v.glossary_propose(root, {"audience": "owner", "revision": pr_al["revision"], "requestId": str(uuid.uuid4()), "change": ch_al})
`, vaultRoot, rgId]);

  await goHash("#inbox?view=questions");
  await until(`${sel('[data-gl-inbox-pager="1"]')}`);
  await clickTrusted('[data-gl-inbox-pager="1"] button:last-child');
  await until(`${sel(".gl-proposal-card")}?.textContent.includes("RG-21")`);

  await goHash("#glossary");
  await until(`${sel(".gl-panel")}`);
  await clickTrusted('[data-gl-tab="proposed"]');
  await until(`[...document.querySelectorAll('.gl-table tbody tr')].some(r => r.textContent.includes('Кандидат-01'))`);

  // GL-A14: 101-term merge_alias search
  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('Кандидат-01')).querySelector('[data-gl-row-action="merge_alias"]').click()`);
  await setField("targetTermSearch", "Z-Target-101");
  await pressKey("Enter", "Enter", 13);
  await until(`[...document.querySelectorAll('dialog select[name="targetTermId"] option')].some(o => o.textContent.includes('Z-Target-101'))`);
  const t101 = await evaluate(`[...document.querySelectorAll('dialog select[name="targetTermId"] option')].find(o => o.textContent.includes('Z-Target-101')).value`);
  await setField("targetTermId", t101);
  await previewAndApply("merge_alias");
  assert.equal(cli(["glossary", "lookup", "--stdin"], {terms: ["Кандидат-01"]}).matches[0].term, "Z-Target-101");

  // GL-A01: forgetPlan preview on Release Gate (shows dependent add_alias count = 1)
  await clickTrusted('[data-gl-tab="active"]');
  await until(`${sel('[data-gl-tab="active"][aria-current="page"]')} && [...document.querySelectorAll('.gl-table tbody tr[data-gl-status="active"]')].some(r => r.textContent.includes('Release Gate'))`);
  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr[data-gl-status="active"]')].find(r => r.textContent.includes('Release Gate')).querySelector('[data-gl-row-action="forget"]').click()`);
  await until(`${sel("dialog.editor-dialog[open] .pref-preview")}?.textContent.includes("Зависимых предложений: 1")`);
  assert.match(await evaluate(`${sel("dialog.editor-dialog[open] .pref-preview")}.textContent`), /Release Gate/);
  await previewAndApply("forget");
  assert.equal(cli(["glossary", "search", "--status", "proposed", "--query", "RG-21"]).items.length, 0);

  // 5. GL-A13: Corrupt glossary/control.json while Context Skill proposal exists -> Inbox keeps Context card + Glossary retry
  const ctrlPath = path.join(vaultRoot, "Settings", "State", "preferences", "glossary", "control.json");
  const backupCtrl = await readFile(ctrlPath, "utf8");
  try {
    await writeFile(ctrlPath, "{corrupt", "utf8");
    await goHash("#inbox?view=questions");
    await until(`${sel('[data-kind="context_proposal"]')} && ${sel(".gl-inbox-err button")}`);
  } finally {
    await writeFile(ctrlPath, backupCtrl, "utf8");
  }
  await clickTrusted(".gl-inbox-err button");
  await until(`!${sel(".gl-inbox-err")} && ${sel(".gl-proposal-card")}`);

  // 6. EN locale + 320px Inbox check
  await command("Page.navigate", {url: new URL("/en/#inbox?view=questions", url).href});
  await until(`${sel('[data-kind="context_proposal"]')} && ${sel(".gl-proposal-card")}`);
  await command("Emulation.setDeviceMetricsOverride", {width: 320, height: 760, deviceScaleFactor: 1, mobile: true});
  await command("Page.bringToFront");
  await assertViewportWidth(command, 320);
}

try {
  if (suite === "remediation") {
    await runRemediationSuite();
    const unexpected = diagnostics.filter(d => !/\/api\/glossary\/(?:preview|proposals)\b.*409 \(Conflict\)/.test(d));
    assert.deepEqual(unexpected, [], unexpected);
  } else {
    await runLifecycleSuite();
    assert.deepEqual(diagnostics, [], diagnostics);
  }
} finally {
  await close();
}
