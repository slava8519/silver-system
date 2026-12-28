import assert from "node:assert/strict";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

async function checkInspector(wait, kind, title, progress) {
  (await wait(`.gantt-group-select[data-selection^='${kind}/']`)).click();
  const heading = await wait(".gantt-inspector-head h2", title);
  const panel = heading.closest(".gantt-inspector");
  const check = (value, message) => { if (!value) throw Error(title + " — " + message); };
  const visible = selector => panel.querySelector(selector)?.checkVisibility() ?? false;
  if (innerWidth >= 1201) {
    const board = document.querySelector(".gantt-board");
    check(panel.getBoundingClientRect().left >= board.getBoundingClientRect().right - 1, "Inspector is not on the right");
  }
  check(heading.textContent === title && !visible(".gantt-kind"), "Duplicate row type");
  const status = ".gantt-inspector-head .gantt-member-status";
  check(visible(status) && panel.querySelector(status).innerText.includes(progress), "Missing readiness " + progress);
  const tabs = [...panel.querySelectorAll(".gantt-inspector-tab")];
  const labels = document.documentElement.lang === "en" ? "Work item|Summary|History" : "Работа|Коротко|История";
  check(tabs.map(tab => tab.textContent).join("|") === labels && tabs.every(tab => tab.offsetWidth), "Missing tabs");
  const panels = [".gantt-identity-body", ".gantt-brief", ".gantt-history"];
  function checkPane(active) {
    check(tabs.every((tab, i) => tab.getAttribute("aria-pressed") === String(i === active)
      && visible(panels[i]) === (i === active)), "Wrong pane for " + tabs[active].textContent);
    if (active) check(visible(panels[active] + " > .gantt-pane-heading .gantt-action"), "Missing journal action");
    if (active === 2) check(visible(".gantt-work-events"), "Missing events from linked work");
    check(panel.scrollWidth <= panel.clientWidth, "Inspector overflow");
  }
  checkPane(0);
  for (const active of [1, 2, 0]) {
    tabs[active].click();
    checkPane(active);
  }
  check(visible(".gantt-edit-outcome"), "Missing outcome editor");
  if (kind === "result") {
    check(visible(".gantt-add-initiative") && visible("a[href^='#okr/']:not([href*='section='])")
      && visible("a[href*='section=initiatives']"), "Missing KR actions");
  }
  const members = panel.querySelector(".gantt-members > summary");
  check(members?.offsetWidth && members.textContent.endsWith(" · 1"), "Missing work count");
  members.click();
  await wait(".gantt-members li button", "Контрольная проверка");
  const more = panel.querySelector(".gantt-initiative-more");
  check(more && !more.open && !visible(".gantt-facts"), "Details should start collapsed");
  more.querySelector("summary").click();
  check(visible(".gantt-facts") && visible(".gantt-obsidian-chip[href^='obsidian://']") && visible("a[href^='#map?']")
    && visible(".gantt-scope-action"), "Missing details or editing actions");
  check(panel.scrollWidth <= panel.clientWidth, "Expanded details overflow");
}

async function exercise(checkInspector) {
  const wait = async (selector, text = "") => {
    for (let n = 0; n < 120; n++) {
      const match = document.querySelector(selector);
      if (match?.textContent.includes(text)) return match;
      await new Promise(resolve => setTimeout(resolve, 40));
    }
    throw Error("Missing " + selector + " " + text + "\n" + document.body.innerText);
  };
  const require = (val, msg) => {if (!val) throw Error(msg);};
  const form = "dialog[open] .outcome-form";
  const set = (box, field, value) => {
    const input = box.elements.namedItem(field);
    require(!input.disabled && input.getClientRects().length, field + " is not editable");
    input.value = value;
    input.dispatchEvent(new Event("input", {bubbles:true}));
  };
  const today = (await wait(".period-date")).value;
  const year = String(Number(today.slice(0,4)) + 1);
  const quarter = box => {
    set(box,"precision","quarter");
    set(box,"year",year);
    set(box,"quarter","Q1");
  };
  (await wait(".period-objective-toggle")).click();
  (await wait("[data-control=edit-cells]")).click();
  (await wait(".period-result .period-outcome-edit")).click();
  const first = await wait(form);
  require(first.elements.mode.value === "metric", "Expected metric by default");
  set(first,"mode","deadline");
  set(first,"start",today);
  set(first,"due",today);
  set(first,"completed",today);
  first.requestSubmit();
  await wait(".period-result .outcome-line","Выполнено в срок");
  require((await wait(".period-result-progress")).textContent === "100%", "Confirmed deadline completion must report 100%");
  require((await wait(".period-objective-progress")).textContent === "100%", "Goal must report 100% from confirmed deadline");
  require(document.querySelector(".period-result .period-reading"), "Missing KR metric when deadline selected");
  (await wait("[data-control=chart]")).click();
  const kr = ".gantt-result .gantt-outcome";
  await wait(".outcome-track .outcome-completed");
  const band = await wait(".gantt-group.gantt-result .gantt-result-range");
  require(band.querySelector(".gantt-fill")?.style.width === "100%", "Expected a filled one-day KR bar");
  require(!document.querySelector(".gantt-result.gantt-outcome-row"), "Deadline took an extra row");
  require((await wait(".gantt-result .gantt-percent")).textContent === "100%", "The Gantt result disagrees with the report");
  const display = await wait(".gantt-layer-trigger");
  display.click();
  (await wait(".gantt-dock-option[data-dock=side]")).click();
  display.click();
  await checkInspector(wait, "result", "КР 1.1 · Отчёт", "100%");
  await wait(".gantt-pending-initiatives","Контрольная проверка");
  await wait(".gantt-facts","≈65%");
  (await wait(kr,"Выполнено в срок")).click();
  const second = await wait(form);
  require(second.elements.namedItem("start").value === today, "Missing planned start");
  set(second,"mode","metric");
  quarter(second);
  require(second.elements.reason.required, "A new deadline requires a reason");
  set(second,"reason","Заказчик согласовал перенос.");
  second.requestSubmit();
  await wait(kr,"→ I квартал " + year);
  await wait(".gantt-result .gantt-metric[data-criterion]");
  await checkInspector(wait, "objective", "Цель 1 · Восстановление", "Готовность не указана");
  (await wait(".gantt-edit-outcome")).click();
  const goal = await wait(form);
  set(goal,"mode","deadline");
  quarter(goal);
  goal.requestSubmit();
  await wait(".gantt-objective .gantt-outcome","I квартал " + year);
  (await wait(".gantt-result .gantt-metric[data-criterion]")).click();
  const placement = await wait("dialog[open] [name=owner]");
  require(!placement.querySelector("[value=objective]").disabled,"Expected objective placement to be available for observable metric");
  placement.closest("dialog").dispatchEvent(new Event("cancel", {cancelable:true}));
  if (!document.querySelector(".gantt-task")) (await wait(".gantt-result .gantt-group-toggle")).click();
  (await wait(".gantt-task","Контрольная проверка")).click();
  (await wait(".gantt-date-actions .gantt-action", "Изменить даты")).click();
  const task = (await wait("dialog[open] .gantt-date-preview")).closest("form");
  set(task, "value", year + "-01-21");
  set(task, "reason", "Согласовано на встрече");
  task.requestSubmit();
  await wait(".gantt-date-preview","→");
  task.requestSubmit();
  await wait(".gantt-task-dates","→ 21.01." + year);
  (await wait("[data-control=report]")).click();
  const head = await wait(".period-objective-toggle");
  if (head.getAttribute("aria-expanded") === "false") head.click();
  await wait(".period-result .outcome-line","→ I квартал " + year);
  await wait(".period-result","3");
  await wait(".period-result .kr-status-chip","Запланировано");
  require(!document.querySelector(".period-result-progress"), "Unmeasured metric KR must not show workEstimate progress");
  require(!document.querySelector(".period-objective-progress"), "Goal with unmeasured metric KR only must not show workEstimate progress");
  require(!document.querySelector(".period-move"), "A task move changed the KR");
  await wait(".period-objective-content > .period-readings","I квартал " + year);
  (await wait("[data-control=present]")).click();
  require(!document.querySelector(".period-outcome-edit"), "Editor visible in presentation");
}
const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);
try {
  await command("Emulation.setDeviceMetricsOverride", {width:1366,height:855,deviceScaleFactor:1,mobile:false});
  await command("Page.navigate", {url});
  await assertViewportWidth(command, 1366);
  const result = await command("Runtime.evaluate", {expression:`(${exercise})(${checkInspector})`,awaitPromise:true});
  assert.ok(!result.exceptionDetails, result.exceptionDetails?.exception?.description);
  await command("Emulation.setDeviceMetricsOverride", {width:390,height:844,deviceScaleFactor:1,mobile:true});
  await assertViewportWidth(command, 390);
  const check = await command("Runtime.evaluate", {expression:`(async () => {
    document.querySelector(".gantt-present-toggle").click();
    document.querySelector('[data-control=chart]').click();
    for (let i=0; i<120; ++i) {
      const goal = document.querySelector(".gantt-objective");
      const pct = document.querySelector(".gantt-result .gantt-percent");
      if (goal && pct && pct.textContent.trim()) {
        return [!document.querySelector(".gantt-goal-progress"), pct.innerText.trim(), pct.offsetWidth > 0, pct.getBoundingClientRect().right <= innerWidth];
      }
      await new Promise(resolve => setTimeout(resolve, 40));
    }
  })()`, awaitPromise:true, returnByValue:true});
  assert.deepEqual(check.result.value, [true,"—",true,true]);
  const english = new URL(url);
  english.searchParams.set("lang", "en");
  await command("Page.navigate", {url:english.href});
  const verifyEnglish = async checkInspector => {
    const wait = async (selector, text = "") => {
      for (let n = 0; n < 120; n++) {
        const el = document.querySelector("html[lang=en] " + selector);
        if (el?.textContent.includes(text)) return el;
        await new Promise(resolve => setTimeout(resolve, 40));
      }
      throw Error("Missing " + selector + "\n" + document.body.innerText);
    };
    const head = await wait(".period-objective-toggle");
    const collapsed = head.getAttribute("aria-expanded") === "false";
    if (collapsed) head.click();
    const kr = await wait(".period-result .kr-status-chip", "Planned");
    const moved = await wait(".period-result .outcome-line");
    (await wait("[data-control=chart]")).click();
    const metric = await wait(".gantt-result [data-criterion] .metric-threshold");
    await checkInspector(wait, "result", "КР 1.1 · Отчёт", "Progress unspecified");
    await checkInspector(wait, "objective", "Цель 1 · Восстановление", "Progress unspecified");
    return [collapsed, kr.textContent, moved.textContent, metric.textContent, document.documentElement.scrollWidth <= innerWidth];
  };
  const englishCheck = await command("Runtime.evaluate", {
    expression:`(${verifyEnglish})(${checkInspector})`, awaitPromise:true, returnByValue:true,
  });
  assert.ok(!englishCheck.exceptionDetails, englishCheck.exceptionDetails?.exception?.description);
  const [collapsed, progress, transfer, metricLabel, fits] = englishCheck.result.value;
  assert.deepEqual([collapsed, progress, metricLabel, fits], [true, "Planned", "Target 3 шт.", true]);
  assert.match(transfer, /→ Q1/);
  assert.deepEqual(diagnostics, []);
} finally {await close();}
