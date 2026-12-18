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
  const end = Date.now() + 5000;
  do {
    if (await evaluate(expression)) return;
    await delay(35);
  } while (Date.now() < end);
  throw Error(expression + " · " + await evaluate("document.body.innerText.slice(-1200)") + diagnostics.join(" "));
}
async function click(selector) {
  const element = "document.querySelector(" + JSON.stringify(selector) + ")";
  await until(element);
  await evaluate(element + ".click()");
}
async function viewport(width, height) {
  await command("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor:1, mobile:false});
  await assertViewportWidth(command, width);
}
async function capture(file) {
  if (!process.env.SB_GATEWAY_TEST_SHOTS) return;
  await evaluate("window.scrollTo(0,0)");
  await delay(80);
  const {data} = await command("Page.captureScreenshot", {format:"png", captureBeyondViewport:true});
  await writeFile(join(process.env.SB_GATEWAY_TEST_SHOTS, file), Buffer.from(data, "base64"));
}
async function key(key) {
  for (const type of ["keyDown", "keyUp"]) await command("Input.dispatchKeyEvent", {type, key, code:key});
}
try {
  const {origin, hash} = new URL(url);
  const request = new URLSearchParams(hash.split("?")[1]).get("confirmation");
  assert.match(request, /^[0-9a-f]{24}$/);
  await command("Page.navigate", {url:origin + "/" + hash});
  await until("document.querySelector('.gateway-review .gateway-warning')");
  await until("document.querySelector('.gateway-review')?.textContent.includes('права владельца')");
  assert.equal(await evaluate("document.querySelector('[data-action=approve], dialog textarea')"), null);
  await command("Page.navigate", {url});
  await until("document.activeElement?.tagName === 'TEXTAREA'");
  assert.equal(await evaluate("document.activeElement.closest('dialog').querySelector('.editor-dialog-head p').textContent"),
    "task_manage · " + request);
  assert.equal(await evaluate("document.activeElement.value"), "");
  assert.ok(await evaluate("document.activeElement.closest('dialog').querySelector('.button-primary').disabled"));
  await key("Escape");
  await until("!document.querySelector('dialog[open]')");
  await until("document.querySelector('.gateway-local')");
  await viewport(1250, 960);
  await click(".theme-switch");
  assert.equal(await evaluate("document.documentElement.dataset.theme"), "light");
  assert.match(await evaluate("document.querySelector('.gateway-local').innerText"), /Исход записи неизвестен/);
  await capture("daily-ru.png");
  await click("[data-action=check-gateway]");
  await until("document.querySelector('.gateway-checks')?.textContent.includes('Есть прямое подключение')");
  await key("Escape");
  await until("document.activeElement?.dataset.action === 'check-gateway'");
  await click("[data-action=approve]");
  await until("document.activeElement?.tagName === 'TEXTAREA'");
  const change = value => evaluate("(()=>{ const input = document.activeElement; input.value=" + JSON.stringify(value)
    + ";input.dispatchEvent(new Event('input',{bubbles:true})) })()");
  await change("wrong");
  assert.ok(await evaluate("document.querySelector('dialog .button-primary').disabled"));
  await change('["task_manage",{"action":"close_with_cascade","id":"sample","revision":"123"}]');
  assert.match(await evaluate("document.querySelector('.gateway-preview').textContent"), /close_with_cascade/);
  await click("dialog .button-primary");
  await until("document.querySelector('.gateway-review')?.textContent.includes('Разрешено на один вызов')");
  await click("[data-action=reconcile]");
  await click("dialog .button-primary");
  await until("!document.querySelector('[data-action=reconcile]')");
  await click("[data-action=toggle-local]");
  await click("dialog .button-primary");
  await until("document.querySelector('[data-action=toggle-local]')?.textContent === 'Возобновить'");
  await click(".theme-switch");
  await command("Page.navigate", {url:new URL("/en/#gateway", url).href});
  await until("document.querySelector('[data-action=toggle-local]')?.textContent === 'Resume'");
  await viewport(360, 760);
  assert.equal(await evaluate("document.documentElement.dataset.theme"), "dark");
  await click("[data-action=toggle-local]");
  await click("dialog .button-primary");
  await until("document.querySelector('[data-action=toggle-local]')?.textContent === 'Pause'");
  await click(".gateway-local details:nth-of-type(2) summary");
  assert.doesNotMatch(await evaluate("document.querySelector('.gateway-local').innerText"), /[а-яё]/i);
  assert.match(await evaluate("document.querySelector('.gateway-rules').innerText"), /task_manage/);
  await assertViewportWidth(command, 360);
  await capture("daily-en-mobile.png");
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
