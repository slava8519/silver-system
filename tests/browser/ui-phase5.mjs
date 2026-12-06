import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);

async function evalValue(expression) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {
    expression,
    awaitPromise: true,
    returnByValue: true
  });
  if (exceptionDetails) {
    throw Error("Browser exception: " + (exceptionDetails.exception?.description || exceptionDetails.text));
  }
  return result.value;
}

async function waitFor(predicate, label, timeoutMs = 15_000) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    try {
      const value = await evalValue(predicate);
      if (value) return value;
    } catch (error) {
      if (!String(error.message).includes("context")) throw error;
    }
    if (Date.now() >= deadline) throw Error("Timed out waiting for " + label + "\n" + diagnostics.join("\n"));
    await delay(40);
  }
}

try {
  await command("Page.navigate", {url});
  await waitFor("Boolean(document.querySelector('main#content:not([aria-busy=true])'))", "initial overview");
  await waitFor("Boolean(document.querySelector('.overview-attention .attention-signal, .overview-attention .attention-calm'))", "attention dashboard");

  // 1. Verify Attention dashboard is visible and CLI commands are folded cleanly
  const overviewState = await evalValue(`(() => ({
    hasAttention: Boolean(document.querySelector('.overview-attention')),
    signals: document.querySelectorAll('.overview-attention .attention-signal').length,
    upcoming: document.querySelectorAll('.overview-attention .attention-item').length,
    commandsFolded: document.querySelector('.overview-commands-fold')?.open === false,
    hasPaletteBtn: Boolean(document.querySelector('.palette-trigger')),
    hasThemeBtn: Boolean(document.querySelector('.theme-switch'))
  }))()`);
  assert.equal(overviewState.hasAttention, true);
  assert.ok(overviewState.signals >= 1, JSON.stringify(overviewState));
  assert.equal(overviewState.commandsFolded, true);
  assert.equal(overviewState.hasPaletteBtn, true);
  assert.equal(overviewState.hasThemeBtn, true);

  // 2. Switch theme auto -> light -> dark and verify dark forest palette (#141916 = rgb(20, 25, 22))
  const themeAfter = await evalValue(`(() => {
    const btn = document.querySelector('.theme-switch');
    btn.click(); // light
    const lightBg = getComputedStyle(document.body).backgroundColor;
    btn.click(); // dark
    const darkBg = getComputedStyle(document.body).backgroundColor;
    return {
      mode: document.documentElement.dataset.theme,
      stored: localStorage.getItem('second-brain:theme'),
      lightBg,
      darkBg
    };
  })()`);
  assert.equal(themeAfter.mode, "dark");
  assert.equal(themeAfter.stored, "dark");
  assert.equal(themeAfter.darkBg, "rgb(20, 25, 22)");
  assert.notEqual(themeAfter.lightBg, themeAfter.darkBg);

  // Reload and verify dark theme persists via theme-init.js
  await command("Page.reload");
  await waitFor("Boolean(document.querySelector('main#content:not([aria-busy=true])'))", "reloaded overview");
  const persistedTheme = await evalValue("document.documentElement.dataset.theme");
  assert.equal(persistedTheme, "dark");

  // 3. Open Command Palette via button/Cmd+K, search real vault note, open via Enter
  await evalValue(`(() => {
    document.querySelector('.palette-trigger').click();
    const input = document.querySelector('.command-palette .palette-input');
    input.value = 'термометр';
    input.dispatchEvent(new Event('input', {bubbles: true}));
  })()`);
  await waitFor("document.querySelectorAll('.command-palette .palette-option').length > 0 && document.querySelector('.command-palette .palette-option-title')?.textContent?.toLowerCase().includes('термометр')", "palette search result");

  await evalValue(`(() => {
    document.querySelector('.command-palette').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
  })()`);
  await waitFor("location.hash.startsWith('#record/') && Boolean(document.querySelector('main#content:not([aria-busy=true])'))", "navigated to note record");

  // 4. Verify Obsidian deep link button in card header and readable Markdown prose
  const recordState = await evalValue(`(() => ({
    obsidianHref: document.querySelector('.record-head .obsidian-open-link')?.getAttribute('href') || '',
    hasSourceBox: Boolean(document.querySelector('.record-source'))
  }))()`);
  assert.ok(recordState.obsidianHref.startsWith("obsidian://open?path="), JSON.stringify(recordState));
  assert.equal(recordState.hasSourceBox, true);

  // 5. Open Gantt plan, select a task, verify side-panel geometry, Obsidian chip, T & Escape keys
  await command("Emulation.setDeviceMetricsOverride", {width: 1440, height: 900, deviceScaleFactor: 1, mobile: false});
  const planId = await evalValue(`(async () => {
    const res = await fetch('/api/plans');
    const data = await res.json();
    return data.items[0]?.id || '';
  })()`);
  assert.ok(planId, "Expected a plan in test vault");
  await evalValue(`location.hash = '#plan/' + encodeURIComponent(${JSON.stringify(planId)})`);
  await waitFor("Boolean(document.querySelector('.gantt-workspace tr[data-task]'))", "gantt rows");

  // Press T to center on today, click first task, verify Obsidian chip, copy link -> toast, Escape -> closes inspector
  const ganttState = await evalValue(`(async () => {
    window.dispatchEvent(new KeyboardEvent('keydown', {key: 't', code: 'KeyT', bubbles: true}));
    const firstRow = document.querySelector('tr[data-task] .gantt-task');
    firstRow.click();
    return true;
  })()`);
  assert.equal(ganttState, true);
  await waitFor("Boolean(document.querySelector('.gantt-inspector .gantt-obsidian-chip'))", "inspector obsidian chip");

  const inspectorCheck = await evalValue(`(() => {
    const ws = document.querySelector('.gantt-workspace');
    const intro = document.querySelector('.gantt-intro');
    const toolbar = document.querySelector('.gantt-toolbar');
    const stage = document.querySelector('.gantt-stage');
    const detail = document.querySelector('.gantt-detail-place');
    const introRect = intro.getBoundingClientRect();
    const toolbarRect = toolbar.getBoundingClientRect();
    const stageRect = stage.getBoundingClientRect();
    const detailRect = detail.getBoundingClientRect();
    return {
      chipHref: document.querySelector('.gantt-inspector .gantt-obsidian-chip')?.getAttribute('href') || '',
      hasDetail: ws?.classList.contains('has-detail'),
      hasSideLayout: ws?.classList.contains('gantt-layout-side'),
      wsDisplay: getComputedStyle(ws).display,
      introScrollHeight: intro.scrollHeight,
      introClientHeight: intro.clientHeight,
      toolbarHeight: toolbarRect.height,
      toolbarOverflowX: toolbar.scrollWidth > toolbar.clientWidth + 1,
      hasTitlePicker: Boolean(document.querySelector('.gantt-title-picker .gantt-plan-chooser')),
      hasTimeGroup: Boolean(document.querySelector('.gantt-toolbar .gantt-time-group')),
      hasDockInPicker: document.querySelectorAll('.gantt-layer-picker [data-control="inspector-dock"]').length === 2,
      gapIntroToStage: Math.abs(stageRect.top - introRect.bottom),
      gapIntroToDetail: Math.abs(detailRect.top - introRect.bottom)
    };
  })()`);
  assert.ok(inspectorCheck.chipHref.startsWith("obsidian://open?path="), JSON.stringify(inspectorCheck));
  assert.equal(inspectorCheck.hasDetail, true);
  assert.equal(inspectorCheck.hasSideLayout, true);
  assert.equal(inspectorCheck.wsDisplay, "grid");
  assert.ok(inspectorCheck.introScrollHeight <= inspectorCheck.introClientHeight + 1, "Side-panel Gantt intro must not clip its own heading: " + JSON.stringify(inspectorCheck));
  assert.ok(inspectorCheck.toolbarHeight <= 44, "Gantt toolbar must fit cleanly in a single row: " + JSON.stringify(inspectorCheck));
  assert.equal(inspectorCheck.toolbarOverflowX, false, "Gantt toolbar must not overflow horizontally at 1440px: " + JSON.stringify(inspectorCheck));
  assert.equal(inspectorCheck.hasTitlePicker, true);
  assert.equal(inspectorCheck.hasTimeGroup, true);
  assert.equal(inspectorCheck.hasDockInPicker, true);
  assert.ok(inspectorCheck.gapIntroToStage <= 1, "Side-panel Gantt intro must sit flush above stage: " + JSON.stringify(inspectorCheck));
  assert.ok(inspectorCheck.gapIntroToDetail <= 1, "Side-panel Gantt intro must sit flush above side inspector: " + JSON.stringify(inspectorCheck));

  // Presentation mode must also keep the toolbar strictly 1 row with no wrapping or zig-zag.
  await evalValue(`document.querySelector('[data-control="present"]').click()`);
  await waitFor("document.body.classList.contains('gantt-present')", "enter presentation mode");
  const presentCheck = await evalValue(`(() => {
    const toolbar = document.querySelector('.gantt-toolbar');
    const intro = document.querySelector('.gantt-intro');
    const stage = document.querySelector('.gantt-stage');
    return {
      toolbarHeight: toolbar.getBoundingClientRect().height,
      toolbarOverflowX: toolbar.scrollWidth > toolbar.clientWidth + 1,
      gapIntroToStage: Math.abs(stage.getBoundingClientRect().top - intro.getBoundingClientRect().bottom),
      printVisible: getComputedStyle(document.querySelector('[data-control="print"]')).display !== 'none'
    };
  })()`);
  assert.ok(presentCheck.toolbarHeight <= 44, "Presentation Gantt toolbar must stay strictly single-row: " + JSON.stringify(presentCheck));
  assert.equal(presentCheck.toolbarOverflowX, false, "Presentation Gantt toolbar must fit cleanly at 1440px: " + JSON.stringify(presentCheck));
  assert.ok(presentCheck.gapIntroToStage <= 1, JSON.stringify(presentCheck));
  assert.equal(presentCheck.printVisible, true);
  await evalValue(`document.querySelector('[data-control="present"]').click()`);
  await waitFor("!document.body.classList.contains('gantt-present')", "exit presentation mode");

  // Expanding plan context ("О плане") and showing an error in .gantt-status must also fit without self-clipping or dead gaps.
  const expandedCheck = await evalValue(`(() => {
    const toggle = document.querySelector('.gantt-context-toggle');
    toggle.click();
    const intro = document.querySelector('.gantt-intro');
    const stage = document.querySelector('.gantt-stage');
    const status = document.querySelector('.gantt-status');
    const err = document.createElement('span');
    err.className = 'field-error';
    err.textContent = 'Проверка ошибки статуса';
    status.replaceChildren(err);
    const introRect = intro.getBoundingClientRect();
    const stageRect = stage.getBoundingClientRect();
    const res = {
      introScrollHeight: intro.scrollHeight,
      introClientHeight: intro.clientHeight,
      gapIntroToStage: Math.abs(stageRect.top - introRect.bottom),
      statusScrollHeight: status.scrollHeight,
      statusClientHeight: status.clientHeight
    };
    status.replaceChildren();
    toggle.click();
    return res;
  })()`);
  assert.ok(expandedCheck.introScrollHeight <= expandedCheck.introClientHeight + 1, "Expanded side-panel Gantt intro must not self-clip: " + JSON.stringify(expandedCheck));
  assert.ok(expandedCheck.gapIntroToStage <= 1, "Expanded side-panel Gantt intro must sit flush above stage: " + JSON.stringify(expandedCheck));
  assert.ok(expandedCheck.statusClientHeight > 10, "Side-panel Gantt status error must be visible: " + JSON.stringify(expandedCheck));
  assert.ok(expandedCheck.statusScrollHeight <= expandedCheck.statusClientHeight + 1, "Side-panel Gantt status error must not self-clip: " + JSON.stringify(expandedCheck));

  // Escape closes inspector
  await evalValue(`window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))`);
  await waitFor("!document.querySelector('.gantt-workspace')?.classList.contains('has-detail')", "escape closes inspector");

  // Trigger refresh -> toast appears
  await evalValue(`document.querySelector('.gantt-plan-actions .button-secondary')?.click()`);
  await waitFor("Boolean(document.querySelector('.toast-stack .toast-item'))", "toast notification");

  const cleanDiagnostics = diagnostics.filter(line => !line.includes("favicon"));
  assert.deepEqual(cleanDiagnostics, [], "Unexpected browser console/page errors:\n" + cleanDiagnostics.join("\n"));
  process.stdout.write(JSON.stringify({ok: true, themeAfter, recordState, inspectorCheck}));
} finally {
  await close();
}
