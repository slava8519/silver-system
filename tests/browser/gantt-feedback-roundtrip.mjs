import assert from "node:assert/strict";
import {connectPage} from "./chromium.mjs";

const [portFile, url, data] = process.argv.slice(2);
const fixture = JSON.parse(data);
const {command, diagnostics, close} = await connectPage(portFile);

async function panel({write, title, event, date, source}, stage) {
  async function find(selector, text = "") {
    const end = Date.now() + 7000;
    do {
      const match = [...document.querySelectorAll(selector)].find(el =>
        el.getClientRects().length && el.textContent.includes(text));
      if (match) return match;
      await new Promise(resolve => setTimeout(resolve, 40));
    } while (Date.now() < end);
    throw Error(selector + " " + text + "\n" + document.body.innerText.slice(-1600));
  }
  await find(".gantt-inspector-head h2", title);
  if (!write) {
    await find(".gantt-brief .gantt-byline", "ИИ");
    await find(".gantt-brief .gantt-summary-text", "копия базы проверена");
    (await find(".gantt-brief .gantt-evidence summary")).click();
    await find(".gantt-brief blockquote", event);
  }
  if (stage === "open" && write) {
    (await find(".gantt-history .gantt-pane-heading .gantt-action")).click();
    (await find("dialog[open] .markdown-live")).focus();
    return;
  }
  if (write) {
    const input = await find("dialog[open] [name=date]");
    input.value = date;
    (await find("dialog[open] .gantt-edit-sources summary")).click();
    (await find("dialog[open] [name=sources]")).value = source;
    (await find("dialog[open] .gantt-form [type=submit]")).click();
  }
  await find(".gantt-history .gantt-event-text", event);
  await find(".gantt-event .gantt-byline", "Вручную");
  (await find(".gantt-event .gantt-evidence summary")).click();
  await find(".gantt-event blockquote", event);
}

async function run(stage) {
  const expression = `(${panel})(${data}, ${JSON.stringify(stage)})`;
  const {exceptionDetails} = await command("Runtime.evaluate", {expression, awaitPromise:true});
  assert.ok(!exceptionDetails, exceptionDetails?.exception?.description || exceptionDetails?.text);
}

try {
  await command("Emulation.setDeviceMetricsOverride", {width:1440, height:980, deviceScaleFactor:1, mobile:false});
  await command("Page.navigate", {url});
  await run("open");
  if (fixture.write) {
    await command("Input.insertText", {text:fixture.event});
    await run("save");
  }
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
