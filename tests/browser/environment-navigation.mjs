import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);

async function read(fn, ...args) {
  const expression = "(" + fn.toString() + ")(..." + JSON.stringify(args) + ")";
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression, awaitPromise:true, returnByValue:true});
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}
async function until(fn, ...args) {
  const deadline = Date.now() + 5500;
  while (Date.now() < deadline) {
    try {
      const result = await read(fn, ...args);
      if (result) return result;
    } catch (error) {
      if (!String(error.message).includes("context")) throw error;
    }
    await delay(35);
  }
  throw Error("Timeout " + fn + "\n" + diagnostics.join("\n") + "\n" + await read(() => document.body.innerText));
}
const ready = selector => until(s => Boolean(document.querySelector("main:not([aria-busy]) " + s)), selector);
const click = selector => read(s => document.querySelector(s).click(), selector);
const key = key => read(k => document.querySelector(".palette-input").dispatchEvent(
  new KeyboardEvent("keydown", {key:k, bubbles:true, cancelable:true})), key);
const input = (selector, value) => read((s, v) => {
  const field = document.querySelector(s);
  field.value = v;
  field.dispatchEvent(new Event("input", {bubbles:true}));
}, selector, value);
async function search(term) {
  await click(".palette-trigger");
  await input(".palette-input", term);
  await until(() => Boolean(document.querySelector(".command-palette[open] .palette-option")));
}
async function resize(width) {
  await command("Emulation.setDeviceMetricsOverride", {width, height:710, deviceScaleFactor:1, mobile:false});
  await until(narrow => Boolean(document.querySelector(".workspace-mobile-tools .theme-switch")) === narrow, width <= 680);
}
async function verifyWidth(width) {
  await assertViewportWidth(command, width);
  const metrics = await read(() => {
    const section = document.querySelector(".section-name");
    return [section.scrollWidth <= section.clientWidth,
      document.querySelector(".palette-trigger").checkVisibility()];
  });
  assert.deepEqual(metrics, [true, true]);
}

try {
  await command("Page.navigate", {url});
  await ready(".filter-row");
  await resize(1440);
  assert.equal(await read(() => Boolean(document.querySelector('#workspace-nav [href="#gateway"]'))), false);
  await click('#workspace-nav a[href="#environments"]');
  await ready(".environment-picker");
  assert.equal(await read(() => document.querySelector("#workspace-nav [aria-current]").textContent), "Окружения");
  await click('.environment-nav [href="#gateway"]');
  await ready(".gateway-empty");
  assert.equal(await read(() => document.querySelector("#workspace-nav [aria-current]").textContent), "Окружения");
  assert.equal(await read(() => document.querySelector(".environment-nav [aria-current]").textContent), "Подключения");
  await click('.environment-nav [href="#environments"]');
  await ready(".environment-picker");
  await click(".environment-picker .pager button:last-child");
  const pagedURL = await read(() => location.hash);
  assert.match(pagedURL, /page=2/);
  const selected = await read(() => {
    const row = document.querySelector(".environment-row:last-child");
    row.focus();
    const id = row.dataset.recordId;
    row.click();
    return id;
  });
  await ready(".environment-detail .record-head");
  assert.match(await read(() => location.hash), new RegExp("&id=" + selected));
  assert.equal(await read(() => document.querySelector(".environment-row[aria-current]").dataset.recordId), selected);
  await click("#workspace-back");
  await until(() => document.activeElement?.classList.contains("environment-row"));
  assert.equal(await read(() => document.activeElement.dataset.recordId), selected);
  assert.equal(await read(() => location.hash), pagedURL);

  await input(".environment-picker input", "Сверка");
  assert.equal(await read(() => document.querySelectorAll(".environment-row").length), 2);
  assert.equal(await read(() => Boolean(document.querySelector(".env-sheet"))), false);
  const filtered = await read(() => location.hash);
  await click(".environment-row");
  await ready(".env-sheet");
  await verifyWidth(1440);
  const selectedURL = await read(() => location.hash);
  await input(".environment-picker input", "поиск без совпадений");
  assert.equal(await read(() => Boolean(document.querySelector(".env-sheet"))), false);
  assert.doesNotMatch(await read(() => location.hash), /&id=/);
  await read(hash => { location.hash = hash.replace("#environments?", "#records?type=note&view=environments&"); }, selectedURL);
  await ready(".env-sheet");
  assert.equal(await read(() => location.hash), selectedURL);
  assert.equal(await read(() => document.querySelector("#workspace-nav [aria-current]").textContent), "Окружения");
  assert.equal(await read(() => document.querySelectorAll(".environment-nav").length), 1);
  for (const width of [901, 680, 390, 320]) {
    await resize(width);
    await verifyWidth(width);
    assert.equal(await read(() => document.querySelector(".environment-switch").checkVisibility()), width <= 900);
  }
  await click(".environment-switch");
  await ready(".environment-picker");
  assert.equal(await read(() => location.hash), filtered);
  await verifyWidth(320);
  await click(".section-picker");
  assert.ok(await read(() => document.querySelector(".language-switch").checkVisibility()));
  await click(".theme-switch");
  await click(".section-picker");
  await click(".theme-switch");
  assert.equal(await read(() => document.documentElement.dataset.resolvedTheme), "dark");
  await click(".section-picker");
  await click(".language-switch");
  await until(() => document.documentElement.lang === "en" && Boolean(document.querySelector(".environment-row")));
  assert.equal(await read(() => location.hash), filtered);
  await verifyWidth(320);

  assert.equal(await read(() => document.querySelector(".section-name").textContent), "Environments");
  assert.equal(await read(() => document.querySelector(".environment-nav [aria-current]").textContent), "All environments");
  await search("Сверка");
  const candidates = await read(() => [...document.querySelectorAll(".palette-option")].map(el => el.innerText));
  assert.equal(candidates.length, 2);
  assert.ok(candidates.every(candidate => candidate.includes("Environment")));
  assert.ok(candidates.some(candidate => candidate.includes("Личное")));
  assert.ok(candidates.some(candidate => candidate.includes("Парфюмерия")));
  await key("Enter");
  assert.equal(await read(() => location.hash), filtered);
  await key("ArrowDown");
  await key("Enter");
  await ready(".env-sheet");
  assert.match(await read(() => location.hash), /^#record\/[^?]+$/);
  assert.equal(await read(() => document.querySelector(".section-name").textContent), "Environments");
  assert.equal(await read(() => document.querySelector('.environment-nav [href="#gateway"]').textContent), "Connections");
  await verifyWidth(320);

  await search("Учебный магазин");
  assert.equal(await read(() => document.querySelector(".palette-option-title").textContent), "Учебный магазин");
  await key("Enter");
  await until(() => document.querySelector(".record-head h1")?.textContent === "Учебный магазин");
  assert.match(await read(() => location.hash), /^#record\/[^?]+$/);
  const citations = await read(() => [...document.querySelectorAll(".env-tab-content .record-prose a")].map(a => a.hash));
  assert.equal(citations.length, 2);
  await click(".env-tab-content .record-prose a");
  await ready(".source-line.highlight");
  assert.equal(await read(() => location.hash), citations[0]);
  assert.match(await read(() => document.querySelector(".source-line.highlight").innerText), /Учебный магазин/);
  await read(hash => { location.hash = hash; }, citations[1]);
  await ready(".field-error");
  assert.equal(await read(() => document.querySelector(".source-line.highlight")), null);
  assert.match(await read(() => document.querySelector(".field-error").textContent), /version differs/);
  await click(".field-error + a");
  await until(() => location.hash.startsWith("#record/") && !document.querySelector(".field-error"));
  await search("Учебный магазин");
  await read(() => [...document.querySelectorAll(".palette-option")].find(el =>
    el.innerText.includes("Go to line") && el.innerText.includes("· Учебный магазин")).click());
  await ready(".source-line.highlight");
  assert.match(await read(() => location.hash), /\?line=\d+&revision=[a-f0-9]{64}/);
  assert.match(await read(() => document.querySelector(".source-line.highlight").innerText), /Учебный магазин/);

  await search("ПробаМакетАнализ");
  await command("Input.dispatchKeyEvent", {type:"keyDown", code:"Enter", key:"Enter", windowsVirtualKeyCode:13});
  await command("Input.dispatchKeyEvent", {type:"keyUp", code:"Enter", key:"Enter", windowsVirtualKeyCode:13});
  let original;
  for (let attempt = 0; attempt < 50 && !original; attempt++) {
    const targets = await command("Target.getTargets");
    original = targets.targetInfos.find(target => target.url.includes("/original/?path="));
    if (!original) await delay(35);
  }
  assert.ok(original, "Search should open the original viewer in a new tab");
  const destination = new URL(original.url);
  assert.equal(destination.searchParams.get("path"), "Sources/Originals/Import/Shop + 2.md");
  assert.equal(destination.searchParams.get("start"), "2");
  const evidence = await read(async href => {
    const response = await fetch(href);
    const doc = new DOMParser().parseFromString(await response.text(), "text/html");
    return [response.status, doc.querySelector(".source-line")?.textContent];
  }, original.url);
  assert.equal(evidence[0], 200);
  assert.match(evidence[1], /ПробаМакетАнализ/);
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
