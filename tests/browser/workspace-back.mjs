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
  for (const [width, height] of [[390, 750], [390, 340], [1440, 750]]) {
    await command("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor:1, mobile:false});
    assert.ok(await evaluate("document.documentElement.scrollWidth <= innerWidth"), "English Gantt fits at " + width);
    const layout = await evaluate(`(() => {
      const board = document.querySelector(".gantt-board");
      const sheet = board.querySelector(".gantt-chart-sheet");
      const grid = sheet.querySelector(".gantt-grid");
      const lane = grid.querySelector("tbody tr:last-child .gantt-lane");
      const tail = getComputedStyle(lane, "::after");
      const tools = document.querySelector(".gantt-add-milestone").getBoundingClientRect();
      const dates = document.querySelector(".gantt-time-group").getBoundingClientRect();
      return {
        overlap: tools.right > dates.left && tools.bottom > dates.top,
        rows: grid.tBodies[0].rows.length,
        closed: parseFloat(getComputedStyle(lane.parentElement).borderBottomWidth) > 0,
        aligned: tail.backgroundImage === getComputedStyle(lane).backgroundImage && tail.pointerEvents === "none",
        viewport: board.clientHeight, scroll: board.scrollHeight, sheet: sheet.offsetHeight, grid: grid.offsetHeight
      };
    })()`);
    assert.equal(layout.rows, 4, "Only the project and its three tasks are rows");
    assert.equal(layout.overlap, false, "The calendar controls leave room for the work actions");
    assert.ok(layout.closed && layout.aligned, "The final rule separates the rows from the non-interactive calendar grid");
    assert.equal(layout.grid > layout.viewport, height === 340);
    assert.ok(Math.abs(layout.sheet - Math.max(layout.grid, layout.viewport)) <= 1, JSON.stringify(layout));
    assert.ok(Math.abs(layout.scroll - layout.sheet) <= 1, "The grid must not add blank scroll space");
  }
  await evaluate(`[...document.querySelectorAll(".gantt-task")].find(b => b.textContent.includes("Собрать стенд")).click()`);
  await ready(".gantt-history .gantt-reading-fields");
  assert.deepEqual(await evaluate(`[...document.querySelectorAll(".gantt-inspector .gantt-reading-fields dt")].map(dt => dt.textContent)`),
    ["Сделано", "Дальше", "Решение"]);
  assert.equal(await evaluate('document.querySelectorAll(".gantt-brief .gantt-reading-items li").length'), 2);
  assert.equal(await evaluate('document.querySelector(".gantt-event time").dateTime'), "2026-12-14");
  assert.equal(await evaluate('document.querySelector(".gantt-event-text p").textContent'), "Стенд готов.");
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
