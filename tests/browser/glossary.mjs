import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {setTimeout as delay} from "node:timers/promises";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

const [portFile, url, rawFixture] = process.argv.slice(2);
const {dirs, cli: [python, ...cliArgs]} = JSON.parse(rawFixture);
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
  if (await evaluate(`Boolean(${sel(prevSel)})`)) {
    await evaluate(`${sel(prevSel)}.click()`);
  }
  await until(`${sel(`[data-gl-apply="${mode}"]:not([disabled])`)}`);
  await clickTrusted(`[data-gl-apply="${mode}"]`);
  await until(`!${sel("dialog.editor-dialog[open]")}`);
}

function proposeTermViaCli(change) {
  const prev = cli(["glossary", "preview", "--stdin"], {audience: "owner", change});
  assert.equal(prev.status, "preview");
  return cli(["glossary", "propose", "--stdin"], {
    audience: "owner",
    change,
    revision: prev.revision,
    requestId: crypto.randomUUID(),
  });
}

try {
  await command("Emulation.setDeviceMetricsOverride", {width: 1280, height: 860, deviceScaleFactor: 1, mobile: false});
  await command("Page.navigate", {url});
  await until(`document.querySelector('meta[name="brain-vault"]')?.dataset.owner === '1'`);
  await until(`${sel(".work-title")}?.textContent === "Навыки и словарь"`);
  assert.equal(await evaluate(`${sel('.ctx-section-nav [aria-current]')}.dataset.ctxSection`), "context");

  // 1. Switch to Glossary tab via section nav & test #glossary alias
  await clickTrusted('.ctx-section-nav [data-ctx-section="glossary"]');
  await until(`${sel(".gl-panel")} && location.hash === "#personalization?section=glossary"`);
  await until(`${sel(".gl-legacy-banner")}?.textContent.includes("устаревшие файлы P5")`);

  // 2. Create "Release Gate" with 5 aliases (tests "+ещё 1" overflow chip)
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

  // 3. Create directional term "ТТ" in Личное & search by alias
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

  // 4. Interactive "Проверить поиск" modal + Escape keyboard close (isDirty: false)
  await clickTrusted('[data-gl-action="lookup"]');
  await setField("lookupTerm", "РГ");
  await clickTrusted('[data-gl-lookup-submit="1"]');
  await until(`${sel(".gl-lookup-results")}?.textContent.includes("Release Gate")`);
  assert.match(await evaluate(`${sel(".gl-lookup-results")}.textContent`), /совпало по алиасу/);
  await pressKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);

  // 5. Propose candidates via CLI ("Изо Е Супер" in Парфюмерия + "РГ-дубль" in vault)
  proposeTermViaCli({
    action: "save_term",
    term: "Изо Е Супер",
    aliases: ["изо е", "Iso E"],
    definition: "",
    outputForm: "Iso E Super",
    question: "Уточнить дозировку в формуле",
    scope: "direction",
    scopeId: dirs.perf,
  });
  proposeTermViaCli({
    action: "save_term",
    term: "РГ-дубль",
    aliases: ["гейт прогонов"],
    definition: "",
    question: "Отдельный термин или алиас?",
    scope: "vault",
  });

  // Lookup shows proposed candidate warning
  await clickTrusted('[data-gl-action="lookup"]');
  await setField("lookupTerm", "изо е");
  await setField("directionId", dirs.perf);
  await clickTrusted('[data-gl-lookup-submit="1"]');
  await until(`${sel(".gl-lookup-results")}?.textContent.includes("Кандидат на уточнении")`);
  await pressKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);

  // Inbox shows "Предложения: навыки и словарь" with both proposed candidates
  await goHash("#inbox?view=questions");
  await until(`document.querySelectorAll('.gl-proposal-card').length === 2`);
  assert.match(await evaluate(`${sel(".pref-library h2")}.textContent`), /Предложения: навыки и словарь/);

  // Jump via #glossary alias to Glossary tab -> switch to "На уточнении"
  await goHash("#glossary");
  await until(`${sel(".gl-panel")} && location.hash === "#personalization?section=glossary"`);
  await clickTrusted('[data-gl-tab="proposed"]');
  await until(`${sel('[data-gl-tab="proposed"][aria-current="page"]')} && document.querySelectorAll('.gl-table tbody tr').length === 2`);

  // Accept "Изо Е Супер" with definition
  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('Изо Е Супер')).querySelector('[data-gl-row-action="accept"]').click()`);
  await setField("definition", "Синтетический древесно-амбровый компонент.");
  await previewAndApply("accept");
  await until(`document.querySelectorAll('.gl-table tbody tr').length === 1`);
  const lkIso = cli(["glossary", "lookup", "--stdin"], {terms: ["изо е"], directionId: dirs.perf});
  assert.equal(lkIso.matches[0].status, "active");
  assert.equal(lkIso.matches[0].outputForm, "Iso E Super");

  // Merge "РГ-дубль" as alias onto "Release Gate"
  await evaluate(`[...document.querySelectorAll('.gl-table tbody tr')].find(r => r.textContent.includes('РГ-дубль')).querySelector('[data-gl-row-action="merge_alias"]').click()`);
  await until(`${sel('dialog.editor-dialog[open] select[name="targetTermId"] option')}`);
  const rgId = await evaluate(`[...document.querySelectorAll('dialog select[name="targetTermId"] option')].find(o => o.textContent.includes('Release Gate')).value`);
  await setField("targetTermId", rgId);
  await previewAndApply("merge_alias");
  await until(`${sel('.gl-table-wrap .empty-state')}`);
  const lkMerged = cli(["glossary", "lookup", "--stdin"], {terms: ["гейт прогонов", "РГ-дубль"]});
  assert.equal(lkMerged.matches.length, 2);
  assert.equal(lkMerged.matches[0].term, "Release Gate");
  assert.equal(lkMerged.matches[1].matchedBy, "alias");

  // 6. Archive & Restore "ТТ", then Forget "ТТ"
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

  // 7. EN locale + 320px narrow viewport + keyboard Tab navigation
  const enUrl = new URL("/en/#glossary", url).href;
  await command("Page.navigate", {url: enUrl});
  await until(`${sel(".work-title")}?.textContent === "Skills & Glossary" && ${sel(".gl-table tbody tr")}`);
  assert.equal(await evaluate(`${sel('[data-page="personalization"]')}.textContent.trim()`), "Skills & Glossary");
  const uiChromeText = await evaluate(`[
    ${sel(".gl-panel .pref-bar")}.innerText,
    ${sel(".gl-switches")}.innerText,
    ${sel('input[name="glQuery"]')}.placeholder,
    ${sel('select[name="glScope"] option[value=""]')}.textContent,
    ${sel('select[name="glScope"] option[value="vault"]')}.textContent,
    ...[...document.querySelectorAll('select[name="glScope"] optgroup')].map(g => g.label),
    ${sel(".gl-filters .text-link")}.textContent,
    ${sel(".gl-panel .pref-tabs")}.innerText,
  ].join(" ")`);
  assert.doesNotMatch(uiChromeText, /[а-яё]/i);

  await command("Emulation.setDeviceMetricsOverride", {width: 320, height: 760, deviceScaleFactor: 1, mobile: true});
  await command("Page.bringToFront");
  await assertViewportWidth(command, 320);

  // Keyboard Tab focus & Escape inside lookup modal at 320px
  await clickTrusted('[data-gl-action="lookup"]');
  await until(`${sel('dialog.editor-dialog[open] input[name="lookupTerm"]')}`);
  await pressKey("Tab", "Tab", 9);
  assert.ok(await evaluate(`document.querySelector('dialog.editor-dialog[open]').contains(document.activeElement)`));
  await pressKey("Escape", "Escape", 27);
  await until(`!${sel("dialog.editor-dialog[open]")}`);

  assert.deepEqual(diagnostics, [], diagnostics);
} finally {
  await close();
}
