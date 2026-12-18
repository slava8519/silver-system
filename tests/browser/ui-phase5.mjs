import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {verifyWorkspace} from "./workspace-design.mjs";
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

async function measurePrintContrast(evalValue, selectors) {
  return evalValue(`(() => {
    const parseRgb = str => {
      const m = str && str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
      if (!m) return null;
      return { r: Number(m[1]), g: Number(m[2]), b: Number(m[3]), a: m[4] === undefined ? 1 : Number(m[4]) };
    };
    const luminance = ({r, g, b}) => {
      const ch = v => { const s = v / 255; return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4); };
      return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b);
    };
    const effectiveBg = el => {
      let cur = el;
      while (cur && cur.nodeType === 1) {
        const c = parseRgb(getComputedStyle(cur).backgroundColor);
        if (c && c.a > 0.05) return c;
        cur = cur.parentElement;
      }
      return { r: 255, g: 255, b: 255, a: 1 };
    };
    const rootStyle = getComputedStyle(document.documentElement);
    const items = [];
    for (const sel of ${JSON.stringify(selectors)}) {
      const el = document.querySelector(sel);
      if (!el) continue;
      const cs = getComputedStyle(el);
      if (cs.display === "none") continue;
      const fg = parseRgb(cs.color);
      const bg = effectiveBg(el);
      const l1 = Math.max(luminance(fg), luminance(bg));
      const l2 = Math.min(luminance(fg), luminance(bg));
      items.push({ sel, fg: cs.color, bg: "rgb(" + bg.r + ", " + bg.g + ", " + bg.b + ")", contrast: Number(((l1 + 0.05) / (l2 + 0.05)).toFixed(2)) });
    }
    return {
      resolvedTheme: document.documentElement.dataset.resolvedTheme,
      colorScheme: rootStyle.colorScheme,
      bodyBg: getComputedStyle(document.body).backgroundColor,
      surfaceCode: rootStyle.getPropertyValue("--surface-code").trim(),
      mastheadBg: rootStyle.getPropertyValue("--masthead-bg").trim(),
      items
    };
  })()`);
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

  await verifyWorkspace(command, evalValue, waitFor);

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

  // Verify @media print under dark mode resets tokens and keeps high contrast
  await command("Emulation.setEmulatedMedia", {media: "print"});
  const overviewPrint = await measurePrintContrast(evalValue, ["p.work-vault", ".work-stat"]);
  assert.equal(overviewPrint.resolvedTheme, "dark");
  assert.equal(overviewPrint.colorScheme, "light");
  assert.equal(overviewPrint.bodyBg, "rgb(255, 255, 255)");
  assert.equal(overviewPrint.surfaceCode, "#f0f2ea");
  assert.equal(overviewPrint.mastheadBg, "#f7f8f1");
  for (const item of overviewPrint.items) {
    assert.ok(item.contrast >= 4.5, "Overview print contrast too low: " + JSON.stringify(item));
  }
  await command("Emulation.setEmulatedMedia", {media: ""});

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
    const title = detail.querySelector('.gantt-inspector-head h2');
    const actions = detail.querySelector('.gantt-pane-actions');
    const facts = detail.querySelector('.gantt-identity-body');
    return {
      titleBelowActions: title.getBoundingClientRect().top >= actions.getBoundingClientRect().bottom,
      titleFillsColumn: Math.abs(title.clientWidth - facts.clientWidth) <= 1,
      titleSize: getComputedStyle(title).fontSize,
      bodySize: getComputedStyle(facts).fontSize,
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
  assert.ok(inspectorCheck.titleBelowActions && inspectorCheck.titleFillsColumn, JSON.stringify(inspectorCheck));
  assert.equal(inspectorCheck.titleSize, "13px");
  assert.equal(inspectorCheck.bodySize, inspectorCheck.titleSize);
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

  // F-01 & F-02: Real 409 conflict inside inspector brief dialog preserves draft, restores focus after inert, and returns focus to trigger on close
  const focusConflictCheck = await evalValue(`(async () => {
    const taskId = document.querySelector('tr[data-task]').dataset.task;
    const trigger = document.querySelector('.gantt-brief .gantt-action');
    trigger.focus();
    trigger.click();
    const dialog = document.querySelector('dialog.editor-dialog[open]');
    const form = dialog.querySelector('form');
    const feedback = form.querySelector('.gantt-form-feedback');
    const textarea = form.querySelector('textarea[name="text"]');
    const submit = form.querySelector('button[type="submit"]');
    const initialFocusedInDialog = dialog.contains(document.activeElement);

    textarea.value = 'Черновик сводки при конфликте';
    textarea.dispatchEvent(new Event('input', {bubbles: true}));

    const taskInfo = await (await fetch('/api/plan/task?id=' + encodeURIComponent(taskId))).json();
    const vaultHeader = document.querySelector('meta[name="brain-vault"]')?.content || '';
    const bgRes = await fetch('/api/plan/task/edit', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', ...(vaultHeader ? {'X-Brain-Vault': vaultHeader} : {})},
      body: JSON.stringify({id: taskId, revision: taskInfo.revision, field: 'brief', text: 'Фоновая правка'}),
    });
    if (!bgRes.ok) throw Error('Background brief update failed: ' + bgRes.status);

    submit.focus();
    submit.click();
    return {
      initialFocusedInDialog,
      feedbackLive: feedback.getAttribute('aria-live'),
    };
  })()`);
  assert.equal(focusConflictCheck.initialFocusedInDialog, true);
  assert.equal(focusConflictCheck.feedbackLive, "polite");
  await waitFor("Boolean(document.querySelector('dialog.editor-dialog[open] .gantt-conflict'))", "409 conflict details in brief dialog");
  const after409 = await evalValue(`(() => {
    const dialog = document.querySelector('dialog.editor-dialog[open]');
    const form = dialog.querySelector('form');
    const submit = form.querySelector('button[type="submit"]');
    const textarea = form.querySelector('textarea[name="text"]');
    const active = document.activeElement;
    return {
      inert: form.inert,
      submitDisabled: submit.disabled,
      draftValue: textarea.value,
      activeInsideForm: form.contains(active) && active !== document.body,
      activeIsSubmit: active === submit,
    };
  })()`);
  assert.equal(after409.inert, false);
  assert.equal(after409.submitDisabled, false);
  assert.equal(after409.draftValue, "Черновик сводки при конфликте");
  assert.equal(after409.activeInsideForm, true, JSON.stringify(after409));
  assert.equal(after409.activeIsSubmit, true, JSON.stringify(after409));

  await evalValue(`document.querySelector('dialog.editor-dialog[open] .work-tools .button-secondary').click()`);
  await waitFor("Boolean(document.querySelector('dialog.editor-discard[open]'))", "discard confirmation dialog");
  await evalValue(`document.querySelector('dialog.editor-discard[open] .button-primary').click()`);
  await waitFor("!document.querySelector('dialog.editor-discard[open]')", "resume editing after discard cancel");
  const afterResumeFocus = await evalValue(`(() => {
    const form = document.querySelector('dialog.editor-dialog[open] form');
    return form.contains(document.activeElement) && document.activeElement !== document.body;
  })()`);
  assert.equal(afterResumeFocus, true);

  await evalValue(`document.querySelector('dialog.editor-dialog[open] .work-tools .button-secondary').click()`);
  await waitFor("Boolean(document.querySelector('dialog.editor-discard[open]'))", "second discard confirmation dialog");
  await evalValue(`document.querySelector('dialog.editor-discard[open] .button-secondary').click()`);
  await waitFor("!document.querySelector('dialog.editor-dialog[open]')", "close brief dialog after discard confirm");
  const restoredToTrigger = await evalValue(`document.activeElement === document.querySelector('.gantt-brief .gantt-action')`);
  assert.equal(restoredToTrigger, true);

  // Escape closes inspector
  await evalValue(`window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))`);
  await waitFor("!document.querySelector('.gantt-workspace')?.classList.contains('has-detail')", "escape closes inspector");

  // Verify Gantt @media print under dark mode keeps light surfaces and readable contrast
  await command("Emulation.setEmulatedMedia", {media: "print"});
  const ganttPrint = await measurePrintContrast(evalValue, [".gantt-group-label", ".gantt-percent", ".gantt-percent-edit", ".gantt-kpi-label", ".gantt-cursor-stamp"]);
  assert.equal(ganttPrint.resolvedTheme, "dark");
  assert.equal(ganttPrint.colorScheme, "light");
  for (const item of ganttPrint.items) {
    assert.ok(item.contrast >= 4.5, "Gantt print contrast too low: " + JSON.stringify(item));
  }
  await command("Emulation.setEmulatedMedia", {media: ""});

  // Trigger refresh -> toast appears
  await evalValue(`document.querySelector('.gantt-plan-actions .button-secondary')?.click()`);
  await waitFor("Boolean(document.querySelector('.toast-stack .toast-item'))", "toast notification");

  // Verify plan report live feedback region (aria-live="polite")
  await evalValue(`location.hash = '#plan/' + encodeURIComponent(${JSON.stringify(planId)}) + '?tab=report'`);
  await waitFor("Boolean(document.querySelector('.period-workspace .gantt-status'))", "plan report status region");
  const reportLive = await evalValue(`document.querySelector('.period-workspace .gantt-status')?.getAttribute('aria-live')`);
  assert.equal(reportLive, "polite");

  // Verify /about.html and /guide @media print under dark mode
  await command("Page.navigate", {url: new URL("/about.html", url).toString()});
  await waitFor("Boolean(document.querySelector('.about-article code'))", "about page");
  await command("Emulation.setEmulatedMedia", {media: "print"});
  const aboutPrint = await measurePrintContrast(evalValue, [".about-brand", ".about-article code", ".about-article pre", ".map-process", ".map-vault"]);
  assert.equal(aboutPrint.resolvedTheme, "dark");
  assert.equal(aboutPrint.colorScheme, "light");
  assert.equal(aboutPrint.bodyBg, "rgb(255, 255, 255)");
  for (const item of aboutPrint.items) {
    assert.ok(item.contrast >= 4.5, "/about.html print contrast too low: " + JSON.stringify(item));
  }
  await command("Emulation.setEmulatedMedia", {media: ""});

  await command("Page.navigate", {url: new URL("/guide", url).toString()});
  await waitFor("Boolean(document.querySelector('.handbook pre'))", "guide page");
  await command("Emulation.setEmulatedMedia", {media: "print"});
  const guidePrint = await measurePrintContrast(evalValue, [".handbook h1", ".handbook pre", ".handbook code"]);
  assert.equal(guidePrint.resolvedTheme, "dark");
  assert.equal(guidePrint.colorScheme, "light");
  for (const item of guidePrint.items) {
    assert.ok(item.contrast >= 4.5, "/guide print contrast too low: " + JSON.stringify(item));
  }
  await command("Emulation.setEmulatedMedia", {media: ""});

  const cleanDiagnostics = diagnostics.filter(line => !line.includes("favicon") && !line.includes("/api/plan/task/edit Failed to load resource: the server responded with a status of 409"));
  assert.deepEqual(cleanDiagnostics, [], "Unexpected browser console/page errors:\n" + cleanDiagnostics.join("\n"));
  process.stdout.write(JSON.stringify({ok: true, themeAfter, recordState, inspectorCheck}));
} finally {
  await close();
}
