import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [file, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(file);
async function read(fn) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {
    expression: "(" + fn + ")()", returnByValue: true, awaitPromise: true,
  });
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

async function until(fn) {
  const deadline = Date.now() + 6000;
  while (Date.now() < deadline) {
    if (await read(fn)) return;
    await delay(30);
  }
  throw Error("Timed out waiting for " + fn);
}

async function reload() {
  await read(() => {document.body.dataset.beforeReload = "1";});
  await command("Page.reload");
  await until(() => document.body && !document.body.dataset.beforeReload
    && document.querySelector(".offplan-dir-filter") && !document.querySelector("main[aria-busy]"));
}

async function chooseKr() {
  await until(() => !!document.querySelector(".offplan-inspector-actions .button-primary"));
  await read(() => document.querySelector(".offplan-inspector-actions .button-primary").click());
  await until(() => !!document.querySelector("dialog[open] form select"));
  const value = await read(() => {
    const [, kr] = document.querySelectorAll("dialog[open] form select");
    kr.selectedIndex = 1;
    return kr.value;
  });
  assert.ok(value);
}

try {
  await command("Page.navigate", {url});
  await until(() => document.querySelectorAll(".offplan-project-select").length === 2);
  const contrast = await read(() => {
    const root = document.documentElement;
    const original = root.dataset.resolvedTheme;
    const action = document.querySelector(".gantt-head-actions .gantt-tool-accent");
    const luminance = color => color.match(/\d+/g).slice(0, 3).map(n => Number(n) / 255)
      .map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
      .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
    action.style.transition = "none";
    const ratios = ["light", "dark"].map(theme => {
      root.dataset.resolvedTheme = theme;
      const style = getComputedStyle(action);
      const a = luminance(style.color);
      const b = luminance(style.backgroundColor);
      return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    });
    root.dataset.resolvedTheme = original;
    action.style.removeProperty("transition");
    return ratios;
  });
  assert.ok(contrast.every(value => value >= 4.5), "New project link contrast: " + contrast);
  await read(() => {
    const row = [...document.querySelectorAll(".offplan-project-select")].find(el => el.textContent.includes("Маяк"));
    row.click();
  });
  await chooseKr();
  // A concurrent owner decision changes only the KR revision after this form has opened.
  await read(async () => {
    const {api} = await import("/shared/api.js");
    const {activeKeyResults, projects} = await api("plan/offplan-gantt");
    const kr = activeKeyResults[0];
    const other = projects.find(p => p.title === "Кедр");
    await api("plan/okr/context", {id: kr.id, revision: kr.revision, projectId: other.id, present: true});
  });
  await read(() => document.querySelector("dialog[open] form").requestSubmit());
  await until(() => !!document.querySelector("dialog[open] .field-error"));
  assert.equal(await read(() => performance.getEntriesByType("resource")
    .find(r => r.name.endsWith("/api/plan/project-membership")).responseStatus), 409);
  assert.ok(await read(() => !!document.querySelector(".offplan-project-row.is-selected")));
  // The select changed without receiving focus. The rejected form must still be dirty.
  assert.equal(await read(() => window.dispatchEvent(new Event("beforeunload", {cancelable:true}))), false);
  await read(() => document.querySelector("dialog[open] form .button-secondary").click());
  await until(() => !!document.querySelector(".editor-discard[open]"));
  await read(() => document.querySelector(".editor-discard .button-secondary").click());
  await until(() => !document.querySelector("dialog[open]"));
  assert.equal(await read(() => window.dispatchEvent(new Event("beforeunload", {cancelable:true}))), true);
  await reload();
  assert.equal(await read(() => document.querySelectorAll(".offplan-project-row").length), 1);
  assert.match(await read(() => document.querySelector(".offplan-project-row").textContent), /Маяк/);
  await chooseKr();
  await read(() => document.querySelector("dialog[open] form").requestSubmit());
  await until(() => !document.querySelector("dialog[open]") && !document.querySelector(".offplan-project-row"));
  await reload();
  assert.equal(await read(() => document.querySelectorAll(".offplan-project-row").length), 0);
  assert.deepEqual(diagnostics.filter(msg => !msg.includes("409")), []);
} finally {
  await close();
}
