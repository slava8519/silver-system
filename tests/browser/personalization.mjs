import assert from "node:assert/strict";
import {writeFile} from "node:fs/promises";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);

async function evaluate(expression) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression, returnByValue:true});
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}
async function until(expression) {
  const end = Date.now() + 5500;
  do {
    if (await evaluate(expression)) return;
    await delay(35);
  } while (Date.now() < end);
  throw Error(expression + " · " + await evaluate("document.body.innerText.slice(-1300)") + diagnostics.join(" "));
}
async function viewport(width, height) {
  await command("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor:1, mobile:false});
  await assertViewportWidth(command, width);
}
async function desktopHeader() {
  for (const width of [681, 900, 1200]) await viewport(width, 960);
  const style = "document.querySelector('#workspace-nav').style";
  await evaluate(style + ".letterSpacing='2px'");
  try {
    for (const width of [1201, 1250, 1440, 1441, 1536, 1760]) {
      await viewport(width, 960);
      assert.ok(await evaluate(`[...document.querySelectorAll('#workspace-nav a, .palette-trigger, .language-switch')].every(link => {
        const r = link.getBoundingClientRect();
        return r.width > 0 && r.left >= 0 && r.right <= document.documentElement.clientWidth
          && link.scrollWidth <= link.clientWidth && document.elementFromPoint(r.x+r.width/2, r.y+r.height/2)?.closest('a,button') === link;
      })`), "All header links and controls fit with wide text at " + width);
    }
  } finally {
    await evaluate(style + ".removeProperty('letter-spacing')");
  }
}
async function capture(file) {
  if (!process.env.SB_PREFERENCE_SHOTS) return;
  await delay(100);
  const {data} = await command("Page.captureScreenshot", {format:"png"});
  await writeFile(join(process.env.SB_PREFERENCE_SHOTS, file + ".png"), Buffer.from(data, "base64"));
}
const element = selector => "document.querySelector(" + JSON.stringify(selector) + ")";
async function click(selector) {
  await until(element(selector));
  await evaluate(element(selector) + ".click()");
}
async function change(name, value) {
  const field = element("dialog [name=" + name + "]");
  await until(field);
  const set = typeof value === "number" ? "f.selectedIndex=" + value : "f.value=" + JSON.stringify(value);
  await evaluate("(()=>{ const f=" + field + ";" + set + ";f.dispatchEvent(new Event('input',{bubbles:true})) })()");
}
async function confirm(action) {
  const selector = "dialog [data-review=" + action + "]:enabled";
  await until(element(selector));
  // Browser-generated clicks test the same deliberate gesture as keyboard/pointer activation.
  await evaluate(element(selector) + ".scrollIntoView({block:'center'})");
  const point = await evaluate("(()=>{ const r=" + element(selector) + ".getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2} })()");
  for (const type of ["mousePressed", "mouseReleased"]) {
    await command("Input.dispatchMouseEvent", {type, ...point, button:"left", clickCount:1});
  }
  await until("!document.querySelector('dialog[open]')");
}
const cards = "document.querySelectorAll('.pref-card').length";
try {
  await command("Page.navigate", {url});
  await until(element(".pref-starters"));
  await desktopHeader();
  await viewport(1366, 880);
  await click(".theme-switch");
  await capture("first-run");
  await click("[data-preset=retrospective]");
  await until(element("dialog [data-review=save]:enabled"));
  assert.equal(await evaluate("document.querySelector('dialog [name=value]').value"), "risks_first");
  await click("dialog .button-secondary");
  await click("[data-action=new]");
  await change("scope", 1);
  await until(element("dialog [data-review=save]:enabled"));
  await click("dialog [data-review=save]");
  assert.ok(await evaluate("!!document.querySelector('dialog[open]')"));
  await capture("save-preview");
  await confirm("save");
  await until(element(".pref-card[data-status=active]"));
  await click("[data-action=pause]");
  await confirm("pause");
  await until(element(".pref-card[data-status=paused]"));
  await click("[data-action=resume]");
  await confirm("resume");
  await until(element(".pref-card[data-status=active]"));
  await click("[data-action=resolve]");
  await change("scope", 1);
  await until(element("dialog .pref-version"));
  await click("dialog input[type=checkbox]");
  await until("document.querySelector('dialog[open]')?.textContent.includes('Задано в запросе')");
  await click("dialog .button-secondary");
  await click("[data-mode=learning]");
  await confirm("configure");
  await until(element("[data-action=signal]"));
  for (let i=1; i<=2; i++) {
    await click("[data-action=signal]");
    await change("operation", "arrivals");
    if (i > 1) {
      await change("task", 2);
      await until("document.querySelector('dialog .pref-preview')?.textContent.includes('Разных задач с такой правкой · 1')");
      await change("task", 1);
    }
    await confirm("signal");
    await until("document.querySelector('.pref-learning')?.textContent.includes('Мои правки · " + i + "')");
  }
  await until(element(".pref-card[data-status=proposed]"));
  await capture("suggestions");
  await evaluate("location.hash='#inbox?view=triage'");
  await until(element(".intake-view [data-action=accept]"));
  await click(".pref-card summary");
  await capture("inbox");
  await click(".pref-card [data-action=accept]");
  await confirm("accept");
  await until("!document.querySelector('.intake-view [data-action=accept]')");
  await evaluate("location.hash='#personalization'");
  await until(cards + "===2");
  await click("[data-action=glossary]");
  await change("scope", 2);
  await change("term", "Aqua");
  await change("value", "Water");
  await confirm("save");
  await until(cards + "===3");
  await click("[data-action=workflow]");
  await change("scope", 3);
  await change("value", "Prepare review");
  await change("order", "last");
  await until("document.querySelector('dialog .pref-example')?.textContent.includes('Открыть источники → Сверить поступления')");
  await confirm("save");
  await until(cards + "===4");
  await capture("library");
  await evaluate("[...document.querySelectorAll('.pref-card')].find(card=>card.querySelector('h3').textContent==='Prepare review').querySelector('.pref-links button').click()");
  await until("document.querySelector('dialog .pref-resolution')?.textContent.includes('read_lines')");
  await capture("workflow");
  await click("dialog .button-secondary");
  await click(".theme-switch");
  await command("Page.navigate", {url:new URL("/en/#personalization", url).href});
  await until("document.querySelector('h1')?.textContent==='Personalization'");
  await desktopHeader();
  await viewport(1201, 960);
  await viewport(360, 820);
  assert.doesNotMatch(await evaluate("document.querySelector('.pref-library').innerText"), /[а-яё]/i);
  await capture("mobile");
  await click("[data-action=forget]");
  await until(element("dialog [data-review=forget]:enabled"));
  assert.ok(await evaluate("document.querySelector('dialog .pref-preview').textContent.includes('Related corrections · 0')"));
  await capture("forget");
  await confirm("forget");
  await until(cards + "===3");
  await assertViewportWidth(command, 360);
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
