import assert from "node:assert/strict";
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
  const end = Date.now() + 5000;
  do {
    if (await evaluate(expression)) return;
    await delay(35);
  } while (Date.now() < end);
  throw Error(expression + " · " + await evaluate("document.body.innerText.slice(-1200)") + diagnostics.join(" "));
}
async function click(selector) {
  await until("document.querySelector(" + JSON.stringify(selector) + ")");
  await evaluate("document.querySelector(" + JSON.stringify(selector) + ").click()");
}
async function viewport(width, height) {
  await command("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor:1, mobile:false});
  await assertViewportWidth(command, width);
}

try {
  await command("Page.navigate", {url});
  await until("document.querySelector('.gateway-scope')");
  assert.equal(await evaluate("document.querySelectorAll('.gateway-row').length"), 1);
  assert.match(await evaluate("document.querySelector('.gateway-scope').innerText"), /not-in-profile/);
  assert.match(await evaluate("document.querySelector('.gateway-events').innerText"), /Слишком большой интервал/);
  await click(".gateway-scope a[href='#gateway']");
  await until("document.querySelectorAll('.gateway-row').length === 2");
  await viewport(1250, 900);
  await click(".gateway .work-head .button-primary");
  await until("document.querySelector('dialog [name=source]')");
  const setKey = text => evaluate("(() => {const e=document.querySelector('dialog [name=source]');e.value=" +
    JSON.stringify(text) + ";e.dispatchEvent(new Event('input',{bubbles:true}))})()");
  await setKey("https://invalid");
  assert.ok(await evaluate("document.querySelector('dialog .button-primary').disabled"));
  await setKey("logs-next");
  assert.match(await evaluate("document.querySelector('dialog textarea').value"), /^\$brain-gateway[\s\S]*logs-next/);
  await click(".gateway-limits summary");
  const setWindow = minutes => evaluate("(() => {const e=document.querySelector('dialog [name=window]');e.value=" +
    JSON.stringify(minutes) + ";e.dispatchEvent(new Event('input',{bubbles:true}))})()");
  await setWindow(0);
  assert.ok(await evaluate("document.querySelector('dialog .button-primary').disabled"));
  await setWindow(15);
  assert.match(await evaluate("document.querySelector('dialog textarea').value"), /Окно, мин · 15/);
  await click("dialog .button-secondary");
  await click(".editor-discard .button-secondary");
  await click('.gateway-row[href="#gateway?source=code"]');
  await until("document.querySelector('.gateway-rules')?.textContent.includes('code__read')");
  const toggle = '[data-action="toggle-access"]';
  await click(toggle);
  await click("dialog .button-secondary");
  assert.equal(await evaluate("document.querySelector('[data-action=toggle-access]').textContent"), "Приостановить");
  await click(toggle);
  await click("dialog .button-primary");
  await until("document.querySelector('[data-action=toggle-access]')?.textContent === 'Возобновить'");
  await click('[data-action="refresh"]');
  await until("document.querySelector('[data-action=refresh]')?.disabled === false");
  assert.equal(await evaluate("document.querySelector('[data-action=toggle-access]').textContent"), "Возобновить");
  await command("Page.navigate", {url:new URL("/en/#gateway?source=code", url).href});
  await until("document.querySelector('[data-action=toggle-access]')?.textContent === 'Resume'");
  assert.equal(await evaluate("document.querySelector('#workspace-nav [aria-current=page]').textContent"), "Environments");
  assert.equal(await evaluate("document.querySelector('.environment-nav [aria-current=page]').textContent"), "Connections");
  await viewport(360, 760);
  await click(toggle);
  await click("dialog .button-primary");
  await until("document.querySelector('[data-action=toggle-access]')?.textContent === 'Pause'");
  assert.equal(await evaluate("document.querySelector('.work-vault').textContent"), "Учебный обзор");
  assert.doesNotMatch(await evaluate("document.querySelector('.gateway-layout').innerText"), /[а-яё]/i);
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
