import assert from "node:assert/strict";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

async function exercise() {
  const wait = async (selector, text = "") => {
    const until = Date.now() + 6000;
    do {
      const match = document.querySelector(selector);
      if (match?.textContent.includes(text)) return match;
      await new Promise(resolve => setTimeout(resolve, 40));
    } while (Date.now() < until);
    throw Error(selector + " " + text + "\n" + document.body.innerText);
  };
  const require = (condition, msg) => { if (!condition) throw Error(msg); };
  const months = await wait(".period-months", "Проверить образцы");
  const toggle = ".period-objective-head h2 button.period-objective-toggle";
  const checkFold = (firstFolded, secondFolded = false) => {
    const buttons = document.querySelectorAll(toggle);
    require(buttons.length === 2, "Expected two objective headings");
    for (const [i, folded] of [firstFolded, secondFolded].entries()) {
      const button = buttons[i];
      require(button.getAttribute("aria-expanded") === String(!folded), "Wrong objective state");
      const panel = document.getElementById(button.getAttribute("aria-controls"));
      require(button.closest(".period-objective").contains(panel), "Wrong objective panel");
      for (const selector of [".period-result", ".period-reading", ".period-months"]) {
        require(!!panel.querySelector(selector)?.getClientRects().length === !folded, "Unexpected visibility of " + selector);
      }
    }
  };
  const selectScope = title => {
    const scope = document.querySelector(".period-tools .gantt-okr-filter");
    scope.value = [...scope.options].find(option => option.textContent === title).value;
    scope.dispatchEvent(new Event("change"));
  };
  checkFold(true, true);
  (await wait(".period-toggle-all", "Раскрыть цели")).click();
  const [past, now, next] = months.children;
  require(now.getAttribute("aria-current") === "date" && now.innerText.includes("Ноябрь"), "Wrong cutoff");
  require(past.offsetTop === next.offsetTop && past.offsetLeft < now.offsetLeft, "Not a grid");
  checkFold(false);
  document.querySelector(toggle).click();
  checkFold(true);
  selectScope("Зимняя серия");
  require(!document.querySelector(toggle + ",.period-toggle-all") && document.querySelector(".period-months").innerText.includes("Проверить образцы"),
    "A focused objective should show its work");
  selectScope("Все цели и КР");
  checkFold(true);
  (await wait(".period-toggle-all", "Свернуть цели")).click();
  checkFold(true, true);
  (await wait(".period-toggle-all", "Раскрыть цели")).click();
  checkFold(false);
  (await wait("[data-control=edit-cells]")).click();
  (await wait('.period-edit[data-month="2026-11"]')).click();
  const form = await wait("dialog[open] .period-form");
  const [done, plan] = form.querySelectorAll("textarea");
  done.value = "Проверили две пробы.";
  plan.value = "Заказать третью.";
  form.requestSubmit();
  await wait(".period-months", done.value);
  (await wait("[data-control=present]")).click();
  await wait("body.gantt-present .period-months", plan.value);
  require(!document.querySelector(".period-edit,.period-body a"), "Editing or evidence is visible");
  require(!document.querySelector(".period-tools").getClientRects().length, "Visible toolbar");
  require(!/Источник|Нет замера/.test(document.body.innerText), "Internal labels in presentation");
  document.querySelector(toggle).click();
  checkFold(true);
  document.querySelector(toggle).click();
  checkFold(false);
  require(document.querySelector(".period-months").innerText.includes(plan.value), "Edited plan lost after expanding");
  window.dispatchEvent(new KeyboardEvent("keydown", {key:"Escape"}));
  (await wait(".period-actions .gantt-tool-accent")).click();
  const snapshots = await wait(".period-snapshots", "Снимок");
  require(snapshots.value && location.hash.includes("snapshot=") && !document.querySelector(".period-actions"), "Snapshot writable");
  snapshots.value = "";
  snapshots.dispatchEvent(new Event("change"));
  await wait("[data-control=edit-cells]");
  (await wait("[data-control=chart]")).click();
  await wait(".gantt-board");
  const selectedDate = new URLSearchParams(location.hash.split("?")[1]).get("asOf");
  require(!!selectedDate, "Lost report date on switching tabs");
  (await wait("[data-control=list]")).click();
  require(location.hash.includes("tab=list"), "Table link points to a different view");
  (await wait("[data-control=chart]")).click();
  require(!location.hash.includes("tab=list"), "Stale table link");
  (await wait("[data-control=report]")).click();
  await wait(".period-body");
  require(document.querySelector(".period-date").value === selectedDate, "Returned to a different quarter");
  checkFold(true, true);
  (await wait(".period-toggle-all", "Раскрыть цели")).click();
}
const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);
try {
  await command("Emulation.setDeviceMetricsOverride", {width:1366, height:820, deviceScaleFactor:1, mobile:false});
  await command("Page.navigate", {url});
  const {exceptionDetails} = await command("Runtime.evaluate", {expression:`(${exercise})()`, awaitPromise:true});
  assert.ok(!exceptionDetails, exceptionDetails?.exception?.description || exceptionDetails?.text);
  await command("Emulation.setDeviceMetricsOverride", {width:390, height:844, deviceScaleFactor:1, mobile:true});
  await assertViewportWidth(command, 390);
  const stack = await command("Runtime.evaluate", {expression:`(() => {
    const [a,b,c] = document.querySelector(".period-months").children;
    return a.offsetTop < b.offsetTop && b.offsetTop < c.offsetTop;
  })()`});
  assert.equal(stack.result.value, true);
  const visibleResults = async () => (await command("Runtime.evaluate", {
    expression: '[...document.querySelectorAll(".period-result")].filter(row => row.getClientRects().length).length',
  })).result.value;
  await command("Runtime.evaluate", {expression: 'document.querySelector(".period-toggle-all").click()'});
  assert.equal(await visibleResults(), 0);
  await command("Emulation.setEmulatedMedia", {media: "print"});
  assert.equal(await visibleResults(), 2, "Printing lost the collapsed objectives");
  await command("Emulation.setEmulatedMedia", {media: "screen"});
  assert.equal(await visibleResults(), 0, "Printing changed the open report");
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
