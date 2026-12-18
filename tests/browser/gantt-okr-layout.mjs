import assert from "node:assert/strict";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

async function layout() {
  const wait = async selector => {
    for (let i = 0; i < 120; i++) {
      const match = document.querySelector(selector);
      if (match) return match;
      await new Promise(resolve => setTimeout(resolve, 40));
    }
    throw Error("Missing " + selector + "\n" + document.body.innerText);
  };
  const rect = el => el.getBoundingClientRect();
  const check = (val, msg) => { if (!val) throw Error(msg); };
  const board = await wait(".gantt-board");
  const heading = await wait(".gantt-okr-layout h1");
  const banner = await wait(".gantt-objective-strip");
  const table = await wait(".gantt-quarter-grid");
  const title = await wait(".gantt-okr-grid th");
  check(heading.textContent === "IV квартал 2026", "Wrong quarter");
  check(rect(banner).top >= rect(board).top && rect(banner).bottom <= rect(title).top + 1, "Goal clipped");
  check(!board.querySelector(".gantt-root,.gantt-ticks"), "Redundant hierarchy or weekly ticks");
  check([...table.querySelectorAll(".gantt-axis-month b")].map(b => b.textContent).join(" ") === "Окт Ноя Дек", "Month names");
  check(rect(title).width > rect(table).width / 2 && rect(title).right < rect(await wait(".gantt-axis")).left, "Missing third column");
  const metric = await wait(".gantt-result td:first-child .metric-caption");
  check(metric.querySelector(".gantt-metric-name").textContent.startsWith("Испытания"), "Short label");
  check(rect(metric).right <= rect(title).right + 1, "Metric escaped the work column");
  check(!board.querySelector(".gantt-metric-mark,.gantt-cell-track .metric-caption"), "Metric on calendar");
  check(board.scrollWidth <= board.clientWidth, "Overflow");
  const fold = await wait(".gantt-result .gantt-group-toggle");
  fold.click();
  check(!board.isConnected && !document.querySelector(".gantt-result-task"), "KR did not collapse");
  await wait(".gantt-result td:first-child .metric-caption");
  (await wait(".gantt-more-tools")).click();
  const zoom = await wait("select[data-control=window]");
  check(rect(zoom).width > 0, "Scale unavailable");
  (await wait("[data-control=next]")).click();
  check((await wait(".gantt-okr-subtitle")).textContent.includes("I квартал 2027"), "Wrong calendar year after navigation");
  const weeks = await wait("select[data-control=window]");
  weeks.value = "42";
  weeks.dispatchEvent(new Event("change"));
  await wait(".gantt-ticks");
  (await wait(".gantt-okr-modes [data-control=list]")).click();
  await wait(".gantt-list-grid .metric-caption");
  (await wait(".gantt-okr-modes [data-control=chart]")).click();
  await wait(".gantt-okr-grid .metric-caption");
}

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);
try {
  await command("Emulation.setDeviceMetricsOverride", {width: 582, height: 758, deviceScaleFactor: 1, mobile: false});
  await command("Page.navigate", {url});
  await assertViewportWidth(command, 582);
  const {exceptionDetails} = await command("Runtime.evaluate", {expression: "(" + layout + ")()", awaitPromise: true});
  assert.ok(!exceptionDetails, exceptionDetails?.exception?.description || exceptionDetails?.text);
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
