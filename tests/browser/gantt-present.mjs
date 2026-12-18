import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [portFile, baseUrl, dataJson] = process.argv.slice(2);
const data = JSON.parse(dataJson);
const {command, diagnostics, close} = await connectPage(portFile);

async function evaluate(expression, userGesture = false) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {
    expression,
    awaitPromise: true,
    userGesture,
    returnByValue: true
  });
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

async function until(condition, message = condition) {
  const deadline = Date.now() + 8000;
  while (Date.now() < deadline) {
    if (await evaluate(`Boolean(${condition})`)) return;
    await delay(35);
  }
  throw Error("Timeout waiting for: " + message + "\nHash: " + await evaluate("location.hash") + "\nText:\n" + await evaluate("document.body.innerText"));
}

async function pressEscape() {
  await command("Input.dispatchKeyEvent", {type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27});
  await command("Input.dispatchKeyEvent", {type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27});
}

try {
  await command("Emulation.setDeviceMetricsOverride", {width: 1440, height: 900, deviceScaleFactor: 1, mobile: false});
  await command("Page.bringToFront");
  await command("Browser.grantPermissions", {permissions: ["clipboardReadWrite", "clipboardSanitizedWrite"], origin: new URL(baseUrl).origin});

  // 1. Open plan Gantt normally, measure masthead + board height, then toggle presentation mode.
  await command("Page.navigate", {url: `${baseUrl}#plan/${encodeURIComponent(data.plan)}?task=${encodeURIComponent(data.task)}&okr=${encodeURIComponent(data.kr)}`});
  await until('document.querySelector(".gantt-inspector") && document.querySelector("[data-control=present]")');
  const normalLayout = await evaluate(`(() => {
    const masthead = document.querySelector(".masthead");
    const board = document.querySelector(".gantt-board");
    return {
      mastheadDisplay: getComputedStyle(masthead).display,
      mastheadHeight: masthead.getBoundingClientRect().height,
      boardHeight: board.getBoundingClientRect().height,
      hasGrip: document.querySelectorAll(".gantt-grip").length > 0,
      hasEditButtons: document.querySelectorAll(".gantt-date-actions, .gantt-readiness-edit, .gantt-add-milestone").length > 0,
      presentLabel: document.querySelector('[data-control="present"]').getAttribute("aria-label")
    };
  })()`);
  assert.equal(normalLayout.mastheadDisplay, "block");
  assert.ok(normalLayout.mastheadHeight > 30);
  assert.equal(normalLayout.hasGrip, true);
  assert.equal(normalLayout.hasEditButtons, true);
  assert.equal(normalLayout.presentLabel, "Режим показа");

  await evaluate('document.querySelector("[data-control=present]").click()');
  await until('document.body.classList.contains("gantt-present") && document.querySelector("[data-control=present]")?.getAttribute("aria-label") === "Выйти из режима показа"');

  const presentLayout = await evaluate(`(() => {
    const visible = sel => {
      const els = [...document.querySelectorAll(sel)];
      return els.some(el => {
        const st = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        return st.display !== "none" && st.visibility !== "hidden" && r.width > 0 && r.height > 0;
      });
    };
    const clickTab = name => document.querySelector('.gantt-initiative-panel .gantt-inspector-tab[value="' + name + '"]')?.click();
    clickTab("brief");
    const briefEditVisible = visible(".gantt-brief > .gantt-pane-heading > .gantt-action");
    clickTab("history");
    const historyAddVisible = visible(".gantt-history > .gantt-pane-heading > .gantt-action");
    const historyEditVisible = visible(".gantt-events > .gantt-event > .gantt-event-head > .gantt-action");
    const evidenceVisible = visible(".gantt-evidence");
    clickTab("work");
    return {
      hash: location.hash,
      mastheadVisible: visible(".masthead"),
      titleVisible: visible(".gantt-heading h1"),
      chooserVisible: visible(".gantt-plan-chooser"),
      zoomVisible: visible('[data-control="window"]'),
      layersVisible: visible(".gantt-layer-trigger"),
      copyVisible: visible('[data-control="copy-link"]'),
      exitVisible: visible('[data-control="present"]'),
      addWorkVisible: visible(".gantt-add-milestone"),
      contextToggleVisible: visible(".gantt-context-toggle"),
      contextVisible: visible(".gantt-plan-context"),
      gripCount: document.querySelectorAll(".gantt-grip").length,
      percentEditCount: document.querySelectorAll(".gantt-percent-edit").length,
      readinessEditVisible: visible(".gantt-readiness-edit"),
      dateActionsVisible: visible(".gantt-date-actions"),
      scopeActionVisible: visible(".gantt-scope-action"),
      parentEditorVisible: visible(".gantt-parent-editor"),
      briefEditVisible,
      historyAddVisible,
      historyEditVisible,
      depAddVisible: visible(".gantt-dependencies > .gantt-pane-heading > .gantt-action"),
      depRemoveVisible: visible(".gantt-dependencies > .gantt-action"),
      evidenceVisible,
      boardHeight: document.querySelector(".gantt-board").getBoundingClientRect().height,
      overflowX: document.documentElement.scrollWidth > innerWidth
    };
  })()`);
  assert.equal(presentLayout.hash, `#plan/${encodeURIComponent(data.plan)}?task=${encodeURIComponent(data.task)}&okr=${encodeURIComponent(data.kr)}&present=1`);
  assert.equal(presentLayout.mastheadVisible, false);
  assert.equal(presentLayout.titleVisible, true);
  assert.equal(presentLayout.chooserVisible, true);
  assert.equal(presentLayout.zoomVisible, true);
  assert.equal(presentLayout.layersVisible, true);
  assert.equal(presentLayout.copyVisible, true);
  assert.equal(presentLayout.exitVisible, true);
  assert.equal(presentLayout.addWorkVisible, false);
  assert.equal(presentLayout.contextToggleVisible, false);
  assert.equal(presentLayout.contextVisible, false);
  assert.equal(presentLayout.gripCount, 0);
  assert.equal(presentLayout.percentEditCount, 0);
  assert.equal(presentLayout.readinessEditVisible, false);
  assert.equal(presentLayout.dateActionsVisible, false);
  assert.equal(presentLayout.scopeActionVisible, false);
  assert.equal(presentLayout.parentEditorVisible, false);
  assert.equal(presentLayout.briefEditVisible, false);
  assert.equal(presentLayout.historyAddVisible, false);
  assert.equal(presentLayout.historyEditVisible, false);
  assert.equal(presentLayout.depAddVisible, false);
  assert.equal(presentLayout.depRemoveVisible, false);
  assert.equal(presentLayout.evidenceVisible, true);
  assert.ok(presentLayout.boardHeight > normalLayout.boardHeight, "Presentation mode should expand board viewport height");
  assert.equal(presentLayout.overflowX, false);

  // 2. Test Copy link button & status announcement.
  await evaluate('document.querySelector("[data-control=copy-link]").click()', true);
  await until('document.querySelector(\'[role="status"].sr-only\')?.textContent === "Ссылка скопирована."');
  const clip = await evaluate('navigator.clipboard.readText().catch(() => null)');
  if (clip !== null) {
    assert.equal(clip, `${new URL(baseUrl).origin}/#plan/${encodeURIComponent(data.plan)}?task=${encodeURIComponent(data.task)}&okr=${encodeURIComponent(data.kr)}&present=1`);
  }

  // 3. Test layer popover + real Escape key behavior in Chromium!
  await evaluate('document.querySelector(".gantt-layer-trigger").click()');
  await until('document.querySelector(".gantt-layer-picker").matches(":popover-open")');
  await pressEscape();
  await until('!document.querySelector(".gantt-layer-picker").matches(":popover-open")');
  await delay(60);
  assert.equal(await evaluate('document.body.classList.contains("gantt-present")'), true, "Escape on open layer popover must NOT exit presentation mode");

  // 4. Test Escape while focus is in inspector: first Escape deselects row, second Escape exits presentation mode.
  await evaluate('document.querySelector(".gantt-detail-place").focus()');
  await pressEscape();
  await until('!document.querySelector(".gantt-inspector")');
  assert.equal(await evaluate('document.body.classList.contains("gantt-present")'), true, "Escape in inspector deselects row first");
  await pressEscape();
  await until('!document.body.classList.contains("gantt-present")');
  assert.equal(await evaluate('location.hash'), `#plan/${encodeURIComponent(data.plan)}?okr=${encodeURIComponent(data.kr)}`);
  assert.equal(await evaluate('getComputedStyle(document.querySelector(".masthead")).display'), "block");

  // 5. Direct navigation to #project-gantt/<id>?present=1, then leave to #overview restores masthead.
  await command("Page.navigate", {url: `${baseUrl}#project-gantt/${encodeURIComponent(data.project)}?present=1`});
  await until('document.body.classList.contains("gantt-present") && document.querySelector("[data-control=present]")?.getAttribute("aria-label") === "Выйти из режима показа"');
  await command("Page.navigate", {url: `${baseUrl}#overview`});
  await until('document.querySelector(".overview-layout")');
  assert.equal(await evaluate('document.body.classList.contains("gantt-present")'), false);
  assert.equal(await evaluate('getComputedStyle(document.querySelector(".masthead")).display'), "block");

  // 6. English UI mode & mobile width check.
  await command("Page.navigate", {url: `${baseUrl}?lang=en#plan/${encodeURIComponent(data.plan)}?present=1`});
  await until('document.documentElement.lang === "en" && document.body.classList.contains("gantt-present")');
  assert.equal(await evaluate('document.querySelector("[data-control=present]").getAttribute("aria-label")'), "Exit presentation mode");
  assert.equal(await evaluate('document.querySelector("[data-control=copy-link]").getAttribute("aria-label")'), "Copy link");
  await command("Emulation.setDeviceMetricsOverride", {width: 390, height: 750, deviceScaleFactor: 1, mobile: false});
  assert.equal(await evaluate('document.documentElement.scrollWidth <= innerWidth'), true, "Mobile presentation mode fits without horizontal overflow");

  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
