import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);
async function evaluate(expression) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression, returnByValue:true});
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}
async function ready(selector) {
  const until = Date.now() + 6000;
  while (Date.now() < until) {
    if (await evaluate(`document.querySelector('main:not([aria-busy])') && Boolean(document.querySelector(${JSON.stringify(selector)}))`)) return;
    await delay(35);
  }
  throw Error("Missing " + selector + "\n" + await evaluate("document.body.innerText"));
}

try {
  await command("Page.navigate", {url});
  await ready(".source-line.highlight");
  for (const width of [340, 1100, 1440]) {
    await command("Emulation.setDeviceMetricsOverride", {width,height:750,deviceScaleFactor:1,mobile:false});
    const visible = await evaluate(`(() => {
      const back = document.querySelector("#workspace-back").getBoundingClientRect();
      return back.width > 0 && back.top >= 0 && document.documentElement.scrollWidth <= innerWidth;
    })()`);
    assert.ok(visible, "Navigation fits at " + width);
  }
  assert.ok(await evaluate("document.querySelector('.source-lines').scrollTop > 0"));
  const back = "document.getElementById('workspace-back').click()";
  await evaluate(back);
  await ready(".record-head");
  assert.equal(await evaluate("location.hash"), new URL(url).hash.split("?")[0]);
  await evaluate(back);
  await ready(".record-row");
  await evaluate(`const field = document.querySelector('input[type=search]');
    field.value = "Маяк"; field.dispatchEvent(new Event('input'));`);
  const filtered = await evaluate("location.hash");
  await evaluate("document.querySelector('.record-row').click()");
  await ready(".record-head");
  await evaluate("document.querySelector('a[href^=\u0022#project-gantt/\u0022]').click()");
  await ready(".gantt-heading");
  await evaluate(back);
  await ready(".record-head");
  await evaluate(back);
  await ready(".record-row");
  assert.equal(await evaluate("location.hash"), filtered);
  assert.equal(await evaluate("document.querySelector('input[type=search]').value"), "Маяк");
  assert.equal(await evaluate("document.querySelectorAll('.record-row').length"), 1);
  await evaluate("document.querySelector('[data-language-switch]').click()");
  await ready("html[lang=en] .record-row");
  assert.equal(await evaluate("location.hash"), filtered);
  assert.equal(await evaluate("document.querySelector('input[type=search]').value"), "Маяк");
  await evaluate("document.querySelector('.record-row').click()");
  await ready(".record-head");
  await evaluate("document.querySelector('a[href^=\u0022#project-gantt/\u0022]').click()");
  await ready(".gantt-heading");
  assert.equal(await evaluate("document.querySelector('.gantt-context-toggle').textContent"), "About the project");
  for (const width of [390, 1440]) {
    await command("Emulation.setDeviceMetricsOverride", {width, height:750, deviceScaleFactor:1, mobile:false});
    assert.ok(await evaluate("document.documentElement.scrollWidth <= innerWidth"), "English Gantt fits at " + width);
  }
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
