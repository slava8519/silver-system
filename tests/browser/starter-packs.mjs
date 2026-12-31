import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {setTimeout as delay} from "node:timers/promises";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

const [portFile, url, rawFixture] = process.argv.slice(2);
const {lang, ids, targets, cli: [python, ...cliArgs]} = JSON.parse(rawFixture);
const L = lang === "en" ? {
  packsBtn: "Starter Packs",
  packTitleDev: "Development Workflow",
  selectPackBtn: "Select pack",
  customizeBtn: "Customize & install",
  firstApprovalRe: /First approval/,
  totalRe: /Total records:\s*6/,
} : {
  packsBtn: "Стартовые пакеты",
  packTitleDev: "Процесс разработки",
  selectPackBtn: "Выбрать пакет",
  customizeBtn: "Настроить и установить",
  firstApprovalRe: /Первое одобрение/,
  totalRe: /Всего записей:\s*6/,
};

const {command, diagnostics, close} = await connectPage(portFile);

function cli(argv, payload) {
  return JSON.parse(execFileSync(python, [...cliArgs, ...argv], {
    encoding: "utf8",
    input: payload === undefined ? undefined : JSON.stringify(payload),
  }));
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

async function viewport(width, height) {
  await command("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: 1, mobile: width <= 480});
  await assertViewportWidth(command, width);
}

try {
  await viewport(1280, 860);
  await command("Page.navigate", {url});
  await until(`document.querySelector('meta[name="brain-vault"]')?.dataset.owner === '1'`);
  await until(`document.documentElement.lang === ${JSON.stringify(lang)}`);
  await until(`${sel(".ctx-panel .ctx-toolbar")}`);

  await clickByText(".ctx-panel .ctx-toolbar", L.packsBtn);
  await until(`${sel("dialog.editor-dialog[open] .ctx-pack-card[data-pack-id='languages']")}`);
  assert.equal(await evaluate("document.querySelectorAll('.ctx-pack-card').length"), 3);
  assert.equal(await evaluate("document.querySelectorAll('.ctx-pack-skill').length"), 11);
  const packsText = await evaluate(`${sel("dialog.editor-dialog[open] .ctx-packs-list")}.textContent`);
  assert.ok(packsText.includes(L.packTitleDev), packsText);
  if (lang === "en") {
    assert.doesNotMatch(packsText, /[А-Яа-яЁё]/);
    const controlsText = await evaluate(`${sel("dialog.editor-dialog[open] .ctx-pack-controls")}.textContent`);
    assert.match(controlsText, /Target kind/);
    assert.match(controlsText, /Coverage/);
  }

  // Expand skill details to inspect VERIFICATION GATE and byte count
  await evaluate(`${sel(".ctx-pack-skill[data-skill-id='dev-planning'] details.ctx-pack-details summary")}.click()`);
  await until(`${sel(".ctx-pack-skill[data-skill-id='dev-planning'] details.ctx-pack-details")}.open`);
  const detailText = await evaluate(`${sel(".ctx-pack-skill[data-skill-id='dev-planning']")}.textContent`);
  assert.match(detailText, /1010 B/);
  assert.match(detailText, /VERIFICATION GATE:/);

  // Select direction IT & coverage subtree, toggle dev-workflow pack (3 skills), preview -> apply
  await evaluate(`(() => {
    const k = ${sel('dialog.editor-dialog[open] select[name="packTargetKind"]')};
    k.value = "direction"; k.dispatchEvent(new Event("change", {bubbles: true}));
    const d = ${sel('dialog.editor-dialog[open] select[name="packTargetDirection"]')};
    d.value = ${JSON.stringify(ids.IT)}; d.dispatchEvent(new Event("change", {bubbles: true}));
    const c = ${sel('dialog.editor-dialog[open] select[name="packCoverage"]')};
    c.value = "subtree"; c.dispatchEvent(new Event("change", {bubbles: true}));
  })()`);
  await clickTrusted('[data-pack-toggle="dev-workflow"]');
  await clickTrusted('[data-packs-preview="save_pack"]');
  await until(`${sel('[data-packs-apply="save_pack"]:not([disabled])')}`);
  assert.match(await evaluate(`${sel("dialog.editor-dialog[open] .pref-preview")}.textContent`), L.firstApprovalRe);
  await clickTrusted('[data-packs-apply="save_pack"]');
  await until(`!${sel("dialog.editor-dialog[open]")} && ${sel(".ctx-panel .pager-range")}`);
  assert.match(await evaluate(`${sel(".ctx-panel .pager-range")}.textContent`), L.totalRe);

  // Verify inherited subtree skills on child project P via CLI
  const cands = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.P, operation: "prepare", audience: "owner", purpose: "owner",
  });
  assert.equal(cands.status, "ok");
  assert.deepEqual(
    cands.candidates.map(c => c.group).sort(),
    ["dev-contract", "dev-planning"],
  );

  // Reopen Starter Packs, test narrow viewport, and customize single skill via save_pair editor
  await clickByText(".ctx-panel .ctx-toolbar", L.packsBtn);
  await until(`${sel("dialog.editor-dialog[open] .ctx-pack-skill[data-skill-id='lang-python']")}`);
  await viewport(360, 820);
  await viewport(1280, 860);
  await evaluate(`${sel(".ctx-pack-skill[data-skill-id='lang-python'] details.ctx-pack-details summary")}.click()`);
  await clickByText(".ctx-pack-skill[data-skill-id='lang-python']", L.customizeBtn);
  await until(`${sel('dialog.editor-dialog[open] [data-context-preview="save_pair"]')}`);
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] input[name="title"]')}.value`), "Python: Production Safety & Anti-Patterns");
  assert.equal(await evaluate(`${sel('dialog.editor-dialog[open] input[name="group"]')}.value`), "lang-python");
  await clickTrusted('[data-context-preview="save_pair"]');
  await until(`${sel('[data-context-apply="save_pair"]:not([disabled])')}`);
  await clickTrusted('[data-context-apply="save_pair"]');
  await until(`!${sel("dialog.editor-dialog[open]")}`);

  const candsPy = cli(["personalization", "context", "candidates", "--stdin"], {
    target: targets.IT, operation: "analyze", audience: "owner", purpose: "owner",
  });
  assert.equal(candsPy.candidates.some(c => c.group === "lang-python"), true);
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
