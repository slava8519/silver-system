import assert from "node:assert/strict";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

const [, , portArg, baseUrl, payloadJson] = process.argv;
const payload = JSON.parse(payloadJson || "{}");

async function evaluate(command, expression) {
  const result = await command("Runtime.evaluate", {
    expression,
    awaitPromise: true,
    returnByValue: true,
  });
  if (result.exceptionDetails) {
    throw new Error(result.exceptionDetails.text || JSON.stringify(result.exceptionDetails));
  }
  return result.result?.value;
}

async function until(command, expression, label, timeoutMs = 15000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    const ok = await evaluate(command, expression);
    if (ok) return ok;
    await new Promise(resolve => setTimeout(resolve, 60));
  }
  const snap = await evaluate(command, `({
    href: location.href,
    text: (document.body?.innerText || "").slice(0, 400),
    monthly: document.querySelectorAll(".delivery-band-monthly").length,
    quarterly: document.querySelectorAll(".delivery-band-quarterly").length,
    deadline: [...document.querySelectorAll(".delivery-card.kr-kind-deadline")].map(el => ({
      id: el.dataset.result,
      parentClass: el.parentElement?.className,
      parentMonth: el.parentElement?.dataset?.month || null,
      title: el.querySelector("h3")?.textContent,
    })),
    qTitles: [...document.querySelectorAll(".delivery-band-quarterly h3")].map(h => h.textContent),
    months: [...document.querySelectorAll(".period-month")].map(m => m.dataset.month),
    dialogs: document.querySelectorAll("dialog[open]").length,
    alert: document.querySelector("dialog[open] [role='alert']")?.textContent || "",
  })`).catch(e => String(e));
  throw new Error(`Timed out waiting for: ${label}; snap=${JSON.stringify(snap)}; diag=${JSON.stringify(diagnostics)}`);
}

async function setViewport(command, width, height = 900) {
  await command("Emulation.setTouchEmulationEnabled", {enabled: width < 650});
  await command("Emulation.setDeviceMetricsOverride", {
    width,
    height,
    deviceScaleFactor: 1,
    mobile: width < 650,
  });
  await evaluate(command, `new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))`);
}

function measurePlanHeader() {
  const intro = document.querySelector(".gantt-intro");
  const tools = document.querySelector(".gantt-toolbar");
  const tabs = [...document.querySelectorAll(".gantt-mode-switch button")];
  const rect = el => {
    const {x, y, width, height} = el.getBoundingClientRect();
    return [x, y, width, height].map(Math.round);
  };
  const positions = tabs.map(rect);
  const more = intro.querySelector(".gantt-more-tools");
  if (more?.offsetWidth && more.getAttribute("aria-expanded") === "false") more.click();

  const controls = [...tools.querySelectorAll("button,input,select")].filter(el => el.offsetWidth);
  const actions = [...intro.querySelectorAll(".gantt-head-actions :is(a,button)")].filter(el => el.offsetWidth);
  const all = [...tabs, ...actions, ...controls];
  const clipped = [intro, tools, ...all].filter(el => {
    const {left, top, right, bottom} = el.getBoundingClientRect();
    const obscured = el.matches("button,a,select,input") &&
      !el.contains(document.elementFromPoint((left + right) / 2, (top + bottom) / 2));
    return obscured || left < -1 || top < -1 || right > document.documentElement.clientWidth + 1 ||
      bottom > innerHeight + 1 || el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1;
  }).map(el => el.dataset.control || el.className || el.textContent);
  // The time group draws one shared border around its controls.
  const heights = all.map(el => (el.closest(".gantt-time-group") || el).offsetHeight);
  return {
    modes: tabs.map(el => el.dataset.control),
    positions, expandedPositions: tabs.map(rect), heights, clipped,
    filters: controls.filter(el => el.matches(".gantt-okr-filter,.metric-window")).length,
  };
}

async function checkDraftRows(command, mode, width) {
  if (mode === "chart") {
    const {overflow, months} = await evaluate(command, `(() => {
      const board = document.querySelector(".gantt-board");
      const planned = [...board.querySelectorAll(".gantt-percent.is-planned")].filter(cell => cell.offsetWidth);
      return {
        overflow: [board, ...planned].map(el => el.scrollWidth - el.clientWidth),
        months: [...board.querySelectorAll(".gantt-axis-month b")].filter(el =>
          el.checkVisibility({visibilityProperty: true}) && el.scrollWidth <= el.clientWidth + 1).length,
      };
    })()`);
    assert.equal(months, 3, `Clipped quarter labels at ${width}px`);
    assert.ok(overflow.length > 1, `No planned cells at ${width}px`);
    assert.ok(overflow.every(px => px <= 1), `Chart or planned status overflow at ${width}px (${overflow})`);
  } else {
    const layout = await evaluate(command, `(() => {
      const head = document.querySelector(".delivery-band-monthly .delivery-band-head");
      head.closest(".period-objective").querySelector(".period-objective-toggle[aria-expanded=false]")?.click();
      const body = head.closest(".period-body");
      const title = head.querySelector(".delivery-band-title").getBoundingClientRect();
      const summary = head.querySelector(".delivery-band-summary").getBoundingClientRect();
      return {
        overflow: body.scrollWidth - body.clientWidth,
        titleWidth: title.width, headWidth: head.getBoundingClientRect().width, summaryWidth: summary.width,
        overlap: title.left < summary.right && summary.left < title.right &&
          title.top < summary.bottom && summary.top < title.bottom,
      };
    })()`);
    assert.ok(layout.overflow <= 1, `Report overflow at ${width}px`);
    assert.ok(layout.titleWidth > 0 && layout.summaryWidth > 0, `Missing metric title or summary at ${width}px`);
    assert.equal(layout.overlap, false, `Metric title covers its summary at ${width}px`);
    if (width < 650) assert.ok(layout.titleWidth >= layout.headWidth * 0.75,
      `Narrow metric title at ${width}px: ${JSON.stringify(layout)}`);
  }
}

async function checkPlanHeader(command) {
  await until(command, `Boolean(document.querySelector(".gantt-board"))`, "draft chart");
  for (const width of [1666, 1280, 582, 481, 390]) {
    await setViewport(command, width);
    // Measure the full desktop, then the smaller workspace with its sidebar.
    if (width > 1200) await evaluate(command, `document.querySelector(".section-picker").click()`);
    if (width === 1280) await fillInput(command, ".gantt-okr-filter[data-control=scope]", payload.objItId);
    let positions;
    for (const [mode, next] of [["chart", "report"], ["report", "chart"], ["chart", null]]) {
      const label = `${mode} at ${width}px`;
      await until(command, `Boolean(document.querySelector(".gantt-mode-switch [data-control='${mode}'][aria-pressed='true']"))`, label);
      await assertViewportWidth(command, width);
      const header = await evaluate(command, `(${measurePlanHeader})()`);
      assert.deepEqual(header.modes, ["chart", "list", "report"], label);
      assert.ok(header.positions.every(([, , w, h]) => w > 0 && h > 0), `Hidden tabs: ${label}`);
      positions ??= header.positions;
      assert.deepEqual(header.positions, positions, `Tabs moved after switching: ${label}`);
      assert.deepEqual(header.expandedPositions, positions, `Tabs moved after expanding: ${label}`);
      assert.deepEqual(header.clipped, [], `Clipped controls: ${label}`);
      assert.equal(header.filters, 3, `Missing filters: ${label}`);
      assert.ok(header.heights.every(height => height === positions[0][3]),
        `Uneven toolbar: ${label} (${header.heights})`);
      await checkDraftRows(command, mode, width);
      if (next) await evaluate(command, `document.querySelector(".gantt-mode-switch [data-control='${next}']").click()`);
    }
    if (width === 1280) await fillInput(command, ".gantt-okr-filter[data-control=scope]", "");
  }
}

async function fillInput(command, selector, value) {
  const ok = await evaluate(command, `(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (!el) return false;
    el.focus();
    el.value = ${JSON.stringify(value)};
    el.dispatchEvent(new Event("input", {bubbles: true}));
    el.dispatchEvent(new Event("change", {bubbles: true}));
    return true;
  })()`);
  assert.equal(ok, true, `Missing input ${selector}`);
}

async function pickSource(command, queryText) {
  const hasFileOptions = await evaluate(command, `(() => {
    const sel = document.querySelectorAll("dialog[open] .okr-proof-step")[0]?.querySelector("select");
    return Boolean(sel && sel.options.length > 1);
  })()`);
  if (!hasFileOptions) {
    await evaluate(command, `(() => {
      const inp = document.querySelectorAll("dialog[open] .okr-proof-step")[0]?.querySelector("input");
      if (!inp) return false;
      inp.focus();
      inp.value = ${JSON.stringify(queryText)};
      inp.dispatchEvent(new Event("input", {bubbles: true}));
      return true;
    })()`);
  }
  await until(command, `(() => {
    const sel = document.querySelectorAll("dialog[open] .okr-proof-step")[0]?.querySelector("select");
    return Boolean(sel && sel.options.length > 1);
  })()`, "source file options");

  await evaluate(command, `(() => {
    const sel = document.querySelectorAll("dialog[open] .okr-proof-step")[0].querySelector("select");
    const match = [...sel.options].find(o => o.text.includes(${JSON.stringify(queryText)})) || sel.options[1];
    sel.value = match.value;
    sel.dispatchEvent(new Event("change", {bubbles: true}));
    return sel.value;
  })()`);

  await until(command, `(() => {
    const sel = document.querySelectorAll("dialog[open] .okr-proof-step")[1]?.querySelector("select");
    return Boolean(sel && sel.options.length > 1);
  })()`, "source line options");

  await evaluate(command, `(() => {
    const sel = document.querySelectorAll("dialog[open] .okr-proof-step")[1].querySelector("select");
    const match = [...sel.options].find(o => o.text.includes("2026-12-15")) || sel.options[1];
    sel.value = match.value;
    sel.dispatchEvent(new Event("change", {bubbles: true}));
    return sel.value;
  })()`);
}

const {command, diagnostics, close} = await connectPage(portArg);

try {
  const planUrl = `${baseUrl}/#plan/${encodeURIComponent(payload.planId)}`;
  await command("Page.navigate", {url: `${planUrl}?draft=1`});
  await checkPlanHeader(command);
  await setViewport(command, 1366, 900);
  await command("Page.navigate", {url: `${planUrl}?tab=report&asOf=${encodeURIComponent(payload.asOf)}`});

  // 1. Report 4-level layout & responsive stacking.
  await until(command, `Boolean(document.querySelector(".delivery-band-monthly.kr-kind-monthly_metric") && document.querySelector(".delivery-band-quarterly.kr-kind-quarterly_metric") && document.querySelector(".period-month[data-month='2026-12'] .delivery-card.kr-kind-deadline"))`, "4-level report render");

  const reportCheck = await evaluate(command, `(() => {
    const monthly = document.querySelector(".delivery-band-monthly.kr-kind-monthly_metric");
    const monthSeries = monthly.querySelector(".delivery-month-series");
    const colsWide = getComputedStyle(monthSeries).gridTemplateColumns.trim().split(/\\s+/).length;
    const deadlineCards = [...document.querySelectorAll(".period-month .delivery-card.kr-kind-deadline")];
    const deadlineTexts = deadlineCards.map(el => el.textContent);
    const hasBadgeWithWeight = deadlineCards.some(el => /\\d+\\s*%/.test(el.querySelector(".kr-weight-badge")?.textContent || ""));
    return {
      monthCards: monthSeries.querySelectorAll(".delivery-month-cell").length,
      colsWide,
      hasQuarterly: Boolean(document.querySelector(".delivery-band-quarterly.kr-kind-quarterly_metric")),
      deadlineCount: deadlineCards.length,
      hasBadgeWithWeight,
      hasGoalYes: deadlineTexts.some(t => t.includes("Цель: Да") || t.includes("Цель — да")),
      hasUnscheduled: Boolean(document.querySelector(".delivery-unset-title")),
      hasGoalMetricsStrip: Boolean(document.querySelector(".delivery-goal-metrics")),
    };
  })()`);

  assert.equal(reportCheck.monthCards, 3);
  assert.ok(reportCheck.colsWide >= 3, `expected >= 3 columns on 1366px viewport, got ${reportCheck.colsWide}`);
  assert.equal(reportCheck.hasQuarterly, true);
  assert.ok(reportCheck.deadlineCount >= 2);
  assert.equal(reportCheck.hasBadgeWithWeight, true);
  assert.equal(reportCheck.hasGoalYes, false);
  assert.equal(reportCheck.hasUnscheduled, false);
  assert.equal(reportCheck.hasGoalMetricsStrip, true);

  await setViewport(command, 480, 900);
  const narrowCols = await evaluate(command, `(() => {
    const el = document.querySelector(".delivery-month-series");
    return el ? getComputedStyle(el).gridTemplateColumns.trim().split(/\\s+/).length : 0;
  })()`);
  await assertViewportWidth(command, 480);
  await setViewport(command, 1366, 900);

  // 2. Quick measure modal with displayNote.
  await evaluate(command, `(() => {
    document.querySelector(".delivery-band-quarterly .delivery-measure-cta")?.click();
    return true;
  })()`);
  await until(command, `Boolean(document.querySelector("dialog[open] form.kr-measure-modal"))`, "quick measure modal open");
  await fillInput(command, "dialog[open] form.kr-measure-modal input[name='value']", "45");
  await fillInput(command, "dialog[open] form.kr-measure-modal input[name='date']", "2026-12-15");
  await fillInput(command, "dialog[open] form.kr-measure-modal input[name='displayNote']", "Декабрьский дашборд");
  await pickSource(command, payload.srcTitle.slice(0, 8));
  await evaluate(command, `(() => {
    document.querySelector("dialog[open] form.kr-measure-modal button[type='submit']")?.click();
    return true;
  })()`);
  await until(command, `!document.querySelector("dialog[open]") && (document.querySelector(".delivery-band-quarterly")?.textContent || "").includes("Декабрьский дашборд")`, "quick measure saved and rendered");

  // 3. draftShowMode toggle + Present persistence.
  const draftBefore = await evaluate(command, `document.querySelector(".gantt-head-actions [data-control='draft-mode']")?.getAttribute("aria-pressed")`);
  assert.equal(draftBefore, "false");
  await evaluate(command, `document.querySelector(".gantt-head-actions [data-control='draft-mode']")?.click()`);
  await until(command, `(() => {
    const btn = document.querySelector(".gantt-head-actions [data-control='draft-mode']");
    return btn?.getAttribute("aria-pressed") === "true" && Boolean(document.querySelector(".kr-draft-badge"));
  })()`, "draft mode toggled on");
  const draftState = await evaluate(command, `(() => {
    const snap = [...document.querySelectorAll("button")].find(b => b.textContent.includes("Сохранить снимок"));
    return {
      hash: location.hash,
      fillCount: document.querySelectorAll(".gantt-fill").length,
      snapDisabled: snap ? snap.disabled : null,
    };
  })()`);
  assert.match(draftState.hash, /draft=1/);
  assert.equal(draftState.fillCount, 0);
  assert.equal(draftState.snapDisabled, true);

  await evaluate(command, `document.querySelector("[data-control='present']")?.click()`);
  await until(command, `document.body.classList.contains("gantt-present")`, "present mode entered");
  const presentDraft = await evaluate(command, `({
    hash: location.hash,
    pressed: document.querySelector("[data-control='draft-mode']")?.getAttribute("aria-pressed"),
    badge: Boolean(document.querySelector(".kr-draft-badge")),
  })`);
  assert.match(presentDraft.hash, /draft=1/);
  assert.equal(presentDraft.pressed, "true");
  assert.equal(presentDraft.badge, true);

  await evaluate(command, `document.querySelector("[data-control='present']")?.click()`);
  await until(command, `!document.body.classList.contains("gantt-present")`, "present mode exited");
  await evaluate(command, `document.querySelector(".gantt-head-actions [data-control='draft-mode']")?.click()`);
  await until(command, `document.querySelector(".gantt-head-actions [data-control='draft-mode']")?.getAttribute("aria-pressed") === "false"`, "draft mode toggled off");

  // 4. 8-column Table (Тип column) & krKind filter.
  await command("Page.navigate", {url: `${planUrl}?tab=list`});
  await until(command, `document.querySelectorAll(".gantt-list-grid thead th").length === 8`, "8-column table render");
  const tableCheck = await evaluate(command, `({
    headers: [...document.querySelectorAll(".gantt-list-grid thead th")].map(th => th.textContent.trim()),
    totalRows: document.querySelectorAll(".gantt-list-grid tbody tr").length,
    badgeOverflow: [...document.querySelectorAll(".gantt-list-grid .kr-type-badge")].map(b =>
      Math.round(b.getBoundingClientRect().right - b.closest("td").getBoundingClientRect().right)),
    percentOverflow: [...document.querySelectorAll(".gantt-list-grid td.gantt-percent")].map(c => c.scrollWidth - c.clientWidth),
  })`);
  assert.equal(tableCheck.headers.length, 8);
  assert.equal(tableCheck.headers[1], "Тип");
  assert.ok(tableCheck.totalRows >= 4);
  assert.ok(tableCheck.badgeOverflow.length > 0 && tableCheck.badgeOverflow.every(px => px <= 1),
    `Table badge overflow: ${tableCheck.badgeOverflow}`);
  assert.ok(tableCheck.percentOverflow.every(px => px <= 1),
    `Table percent overflow: ${tableCheck.percentOverflow}`);

  await evaluate(command, `(() => {
    const sel = document.querySelector("[data-control='kr-kind']");
    sel.value = "monthly_metric";
    sel.dispatchEvent(new Event("change", {bubbles: true}));
    return true;
  })()`);
  await until(command, `document.querySelectorAll(".gantt-list-grid tbody tr").length < ${tableCheck.totalRows}`, "krKind table filter narrowed");
  await evaluate(command, `(() => {
    const sel = document.querySelector("[data-control='kr-kind']");
    sel.value = "";
    sel.dispatchEvent(new Event("change", {bubbles: true}));
    return true;
  })()`);

  // 5. OKR Board: Unified KR Form (create + edit), Weight Allocator, Ordering.
  await command("Page.navigate", {url: `${baseUrl}/#okr?plan=${encodeURIComponent(payload.planId)}`});
  await until(command, `Boolean(document.querySelector("table.okr-table"))`, "okr board render");

  await evaluate(command, `(() => {
    const btn = [...document.querySelectorAll("button.okr-editor")].find(b => b.textContent.includes("Добавить ключевой результат"));
    btn?.click();
    return Boolean(btn);
  })()`);
  await until(command, `Boolean(document.querySelector("dialog[open] form.okr-form"))`, "unified KR create form");
  await fillInput(command, "dialog[open] form.okr-form select[name='objectiveId']", payload.objItId);
  await fillInput(command, "dialog[open] form.okr-form input[name='title']", "Новый браузерный КР");
  await fillInput(command, "dialog[open] form.okr-form input[name='weight']", "10");
  await fillInput(command, "dialog[open] form.okr-form select[name='krKind']", "deadline");
  await fillInput(command, "dialog[open] form.okr-form input[name='dueMonth']", "2026-12");
  await evaluate(command, `document.querySelector("dialog[open] form.okr-form button[type='submit']")?.click()`);
  await until(command, `!document.querySelector("dialog[open]") && (document.querySelector("table.okr-table")?.textContent || "").includes("Новый браузерный КР")`, "new KR created on board");

  // Edit that KR from deadline -> quarterly_metric with reason & ownerConfirmed.
  await evaluate(command, `(() => {
    const row = [...document.querySelectorAll("table.okr-table tr")].find(tr => tr.textContent.includes("Новый браузерный КР"));
    const btn = [...(row?.querySelectorAll("button") || [])].find(b => b.textContent.trim() === "Редактировать");
    btn?.click();
    return Boolean(btn);
  })()`);
  await until(command, `Boolean(document.querySelector("dialog[open] form.okr-form"))`, "unified KR edit form");
  await fillInput(command, "dialog[open] form.okr-form select[name='krKind']", "quarterly_metric");
  await fillInput(command, "dialog[open] form.okr-form input[name='reason']", "Перевод на квартальную метрику");
  await evaluate(command, `(() => {
    const labels = [...document.querySelectorAll("dialog[open] .kr-criteria-builder label")];
    const setByLabel = (prefix, val) => {
      const lbl = labels.find(l => l.textContent.trim().startsWith(prefix));
      const inp = lbl?.querySelector("input");
      if (!inp) return false;
      inp.focus();
      inp.value = val;
      inp.dispatchEvent(new Event("input", {bubbles: true}));
      inp.dispatchEvent(new Event("change", {bubbles: true}));
      return true;
    };
    setByLabel("Что проверяем", "Индекс качества");
    setByLabel("Единица измерения", "%");
    setByLabel("Порог", "80");
    const prim = document.querySelector("dialog[open] .kr-criteria-builder input[name='primary']");
    if (prim && prim.checked) prim.click();
    const cb = document.querySelector("dialog[open] form.okr-form input[name='ownerConfirmed']");
    if (cb && !cb.checked) cb.click();
    document.querySelector("dialog[open] form.okr-form button[type='submit']")?.click();
    return true;
  })()`);
  await until(command, `!document.querySelector("dialog[open]") && (() => {
    const row = [...document.querySelectorAll("table.okr-table tr")].find(tr => tr.textContent.includes("Новый браузерный КР"));
    return Boolean(row && row.querySelector(".kr-kind-quarterly_metric"));
  })()`, "KR kind switched non-destructively to quarterly_metric");

  // Weight allocator modal on objective 1.
  await evaluate(command, `(() => {
    const btn = [...document.querySelectorAll("button.okr-row-action")].find(b => b.textContent.trim() === "Веса КР");
    btn?.click();
    return Boolean(btn);
  })()`);
  await until(command, `Boolean(document.querySelector("dialog[open] form.kr-weight-modal"))`, "weight allocator modal open");
  await evaluate(command, `(() => {
    const eq = [...document.querySelectorAll("dialog[open] form.kr-weight-modal button")].find(b => b.textContent.includes("Поровну"));
    eq?.click();
    return true;
  })()`);
  await until(command, `Boolean(document.querySelector("dialog[open] form.kr-weight-modal .kr-weight-sum.is-valid"))`, "weight sum valid 100%");
  await evaluate(command, `document.querySelector("dialog[open] form.kr-weight-modal button[type='submit']")?.click()`);
  await until(command, `!document.querySelector("dialog[open]")`, "weight allocator saved");

  // Ordering down on first deadline KR in objective 1.
  const orderBefore = await evaluate(command, `[...document.querySelectorAll("table.okr-table tbody")[0].querySelectorAll("[data-order-id]")].map(a => a.dataset.orderId)`);
  const movedId = await evaluate(command, `(() => {
    const tbody = document.querySelectorAll("table.okr-table tbody")[0];
    const down = [...tbody.querySelectorAll("button.okr-row-action")].find(b => b.textContent.trim() === "↓" && b.closest("th.okr-kr"));
    const id = down?.closest("th.okr-kr")?.querySelector("[data-order-id]")?.dataset.orderId || "";
    down?.click();
    return id;
  })()`);
  assert.ok(movedId, "expected a ↓ reorder button between same-kind KRs");
  await until(command, `(() => {
    const after = [...document.querySelectorAll("table.okr-table tbody")[0].querySelectorAll("[data-order-id]")].map(a => a.dataset.orderId);
    return after.indexOf(${JSON.stringify(movedId)}) > ${orderBefore.indexOf(movedId)};
  })()`, "KR reordered downward");

  // 6. Criterion rename & delete on #okr/:id.
  await command("Page.navigate", {url: `${baseUrl}/#okr/${encodeURIComponent(payload.krDeadlineId)}?plan=${encodeURIComponent(payload.planId)}`});
  await until(command, `(document.querySelector("table.okr-criteria-table")?.textContent || "").includes("Вспомогательный критерий")`, "criterion table render");

  await evaluate(command, `(() => {
    const tr = [...document.querySelectorAll("table.okr-criteria-table tr")].find(r => r.textContent.includes("Вспомогательный критерий"));
    [...(tr?.querySelectorAll("button") || [])].find(b => b.textContent.trim() === "Переименовать")?.click();
    return true;
  })()`);
  await until(command, `Boolean(document.querySelector("dialog[open] form input[name='shortLabel']"))`, "criterion rename modal");
  await fillInput(command, "dialog[open] form input[name='title']", "Переименованный критерий");
  await fillInput(command, "dialog[open] form input[name='shortLabel']", "Коротко");
  await evaluate(command, `document.querySelector("dialog[open] form button[type='submit']")?.click()`);
  await until(command, `!document.querySelector("dialog[open]") && (document.querySelector("table.okr-criteria-table")?.textContent || "").includes("Переименованный критерий")`, "criterion renamed");

  await evaluate(command, `(() => {
    const tr = [...document.querySelectorAll("table.okr-criteria-table tr")].find(r => r.textContent.includes("Переименованный критерий"));
    [...(tr?.querySelectorAll("button") || [])].find(b => b.textContent.trim() === "Удалить")?.click();
    return true;
  })()`);
  await until(command, `Boolean(document.querySelector("dialog[open] .gantt-date-preview"))`, "criterion delete preview modal");
  await evaluate(command, `document.querySelector("dialog[open] form button[type='submit']")?.click()`);
  await until(command, `(document.querySelector("dialog[open] form button[type='submit']")?.textContent || "").includes("Удалить критерий")`, "criterion delete preview confirmed");
  await evaluate(command, `document.querySelector("dialog[open] form button[type='submit']")?.click()`);
  await until(command, `!document.querySelector("dialog[open]") && !(document.querySelector("table.okr-criteria-table")?.textContent || "").includes("Переименованный критерий")`, "criterion deleted");

  // 7. Carryover modal -> next quarter draft.
  await command("Page.navigate", {url: planUrl});
  await until(command, `Boolean(document.querySelector(".gantt-context-toggle"))`, "gantt context toggle");
  await evaluate(command, `document.querySelector(".gantt-context-toggle")?.click()`);
  await until(command, `Boolean([...document.querySelectorAll("#gantt-plan-context button")].find(b => b.textContent.includes("Подготовить следующий квартал")))`, "carryover button visible");
  await evaluate(command, `[...document.querySelectorAll("#gantt-plan-context button")].find(b => b.textContent.includes("Подготовить следующий квартал"))?.click()`);
  await until(command, `Boolean(document.querySelector("dialog[open] form.kr-carryover-modal button[type='submit']:not(:disabled)"))`, "carryover modal loaded");
  await fillInput(command, "dialog[open] form.kr-carryover-modal input[name='period']", "2027-Q1");
  await fillInput(command, "dialog[open] form.kr-carryover-modal input[name='title']", "План 2027-Q1 перенос");
  await evaluate(command, `document.querySelector("dialog[open] form.kr-carryover-modal button[type='submit']")?.click()`);
  await until(command, `Boolean(document.querySelector("dialog[open] .kr-carryover-preview:not([hidden])"))`, "carryover preview ready");
  await evaluate(command, `(() => {
    const btn = [...document.querySelectorAll("dialog[open] form.kr-carryover-modal button")].find(b => b.textContent.includes("Создать черновик"));
    btn?.click();
    return Boolean(btn);
  })()`);
  await until(command, `!document.querySelector("dialog[open]") && (document.body.textContent || "").includes("План 2027-Q1 перенос")`, "carryover draft opened");

  assert.deepEqual(diagnostics, []);
  assert.equal(narrowCols, 1, `expected 1 column at 480px viewport for .delivery-month-series, got ${narrowCols}`);
} finally {
  await close();
}
