import assert from "node:assert/strict";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

async function changeTask({find, wait, change, first, data, source, submit, placed, check}) {
  const title = await wait('[data-selection="result/' + first.first + '"]');
  const toggle = title.closest("tr").querySelector(".gantt-group-toggle");
  if (toggle.getAttribute("aria-expanded") === "false") toggle.click();
  (await wait('[data-selection="' + first.task + '"]')).click();
  (await wait(".gantt-date-actions .gantt-action")).click();
  const task = (await wait("dialog[open] .gantt-date-preview")).closest("form");
  change(task.elements.value, data.proposed + "-03");
  task.elements.customerDecision.click();
  change(task.elements.reason, "Согласована новая дата проверки");
  source(task, data.work);
  task.requestSubmit();
  await wait(".gantt-date-preview", el => el.textContent.includes("→"));
  await submit(task);
  await wait(".gantt-task-dates", el => el.textContent.includes("→"));
  find("[data-control=report]").click();
  await wait(".delivery-decision", row => row.textContent.includes("Проверить стенды"));
  check(find('.delivery-decision a[href*="' + first.task + '"]'),"Missing decision link to work");
  placed(first.first,data.agreed);
}

async function dashboard(data, phase, changeTask) {
  const find = selector => document.querySelector(selector);
  const all = selector => [...document.querySelectorAll(selector)];
  const check = (val, message) => {if (!val) throw Error(message + "\n" + document.body.innerText);};
  const wait = async (selector, condition = () => true) => {
    for (let i=0; i<160; i++) {
      const row = find(selector);
      if (row && condition(row)) return row;
      await new Promise(resolve => setTimeout(resolve,35));
    }
    check(false, "Missing " + selector);
  };
  const submit = async form => {
    check(form.reportValidity(), "Invalid " + form.querySelector(":invalid")?.name);
    form.requestSubmit();
    await wait("body", () => !form.isConnected && !find("[aria-busy=true]"));
  };
  const change = (input, value) => {
    input.value = value;
    input.dispatchEvent(new Event("input",{bubbles:true}));
    input.dispatchEvent(new Event("change",{bubbles:true}));
  };
  const source = (form, ref) => {
    for (const [k,v] of Object.entries({sourcePath:ref.path,sourceLine:ref.line,sourceQuote:ref.quote})) change(form.elements[k], v);
  };
  const kr = id => '.delivery-card[data-result="' + id + '"]';
  const edit = async id => {
    (await wait(kr(id) + " .period-outcome-edit")).click();
    return wait("dialog[open] .outcome-form");
  };
  const first = data.goals[0];
  const expand = async () => {
    await wait(".period-objective-toggle");
    for (const el of all('.period-objective-toggle[aria-expanded="false"]')) el.click();
  };
  const placed = (id,month) => check(all(kr(id)).length === 1 && find(kr(id)).closest(".period-month")?.dataset.month === month,
    "KR did not appear once in " + month);
  if (phase === "en") {
    await wait("html[lang=en] .delivery-objective");
    await expand();
    check(all(".delivery-card").length === 5 && find(".delivery-decision").textContent.includes("Customer decision"),
      "Move absent from English report");
    check(find(".metric-threshold").textContent.includes("Target ≥4"),"English threshold missing");
    return;
  }
  await expand();
  if (phase === "present") {
    check(!find(".period-edit") && !find(".delivery-chart-link") && !find(".gantt-evidence"),"Editor or sources projected");
    check(find(".delivery-summary").textContent.includes("Стенды проверены"),"Lost summary in presentation");
    check(!find(".delivery-escalation"),"Empty issue projected");
    return;
  }
  if (phase === "transfer") {
    const form = await edit(first.second);
    form.querySelector(".delivery-transfer").click();
    const move = await wait("dialog[open] .transfer-form");
    await wait('[name=targetPlanId] option[value="' + data.target + '"]');
    change(move.elements.targetPlanId,data.target);
    await wait('[name=targetObjectiveId] option[value="' + data.nextGoal + '"]');
    change(move.elements.targetObjectiveId,data.nextGoal);
    move.elements.customerDecision.click();
    change(move.elements.reason,"Заказчик перенёс выпуск");
    source(move,data.decision);
    move.requestSubmit();
    await wait(".transfer-form .outcome-preview", row => !row.hidden && row.textContent.includes("актуальный"));
    placed(first.second, data.proposed);
    await submit(move);
    await wait(".delivery-decision", row => row.textContent.includes("По решению заказчика"));
    check(!find(kr(first.second)) && find(".delivery-decision a[href*='" + data.target + "']"), "Move duplicated or unreachable");
    check(find(".delivery-composition").textContent.includes("актуальный — 1 КР"),"No recomputed composition");
    const snapshots = await wait(".period-snapshots");
    change(snapshots,snapshots.options[1].value);
    await wait(kr(first.second));
    check(!find(".period-edit") && all(".delivery-decision").length === 2,"Snapshot changed");
    placed(first.second, data.proposed);
    return;
  }
  if (phase === "issue") {
    (await wait("[data-control=edit-cells]")).click();
    const start = async key => {
      (await wait('[data-fragment="' + key + '"][data-goal="' + first.id + '"]')).click();
      return wait("dialog[open] .period-form");
    };
    check(find(".delivery-escalation").textContent.includes("Не проверено"),"Default issue state is not unchecked");
    const summary = await start("summary");
    change(summary.querySelector("textarea"), "Стенды проверены частично.");
    await submit(summary);
    const issue = await start("escalation");
    change(issue.elements.resultId,first.first);
    change(issue.elements.blocked,"Доступ закрыт");
    change(issue.elements.action,"Службе доступа выдать пропуск");
    source(issue,data.proof);
    check(!issue.checkValidity(), "Unconfirmed escalation accepted");
    for (const key of ["confirmed","unresolved","external"]) issue.elements[key].click();
    await submit(issue);
    const problem = await wait(".delivery-escalation p",row => row.textContent.includes(data.agreed));
    const grid = problem.closest(".delivery-objective").querySelector(".delivery-grid");
    check((find(".delivery-summary p").compareDocumentPosition(grid) & 4) && (grid.compareDocumentPosition(problem) & 4),
      "Briefing sections in wrong order");
    check(find(".delivery-escalation .gantt-evidence a[href*='/source/']"), "Missing issue evidence");
    const move = await edit(first.first);
    change(move.elements.dueMonth,data.proposed);
    move.elements.customerDecision.click();
    change(move.elements.reason,"Заказчик изменил месяц сдачи");
    source(move,data.revised);
    await submit(move);
    await wait(".delivery-escalation small", el => el.textContent.includes("Нужна повторная проверка"));
    placed(first.first,data.proposed);
    check(!find(".delivery-escalation p") && all(".delivery-decision").length === 2, "Unverified issue or absent move");
    const fresh = await start("summary");
    change(fresh.querySelector("textarea"), "Стенды проверены частично.");
    await submit(fresh);
    const review = await start("escalation");
    change(review.elements.actionMode,"empty");
    source(review,data.cleared);
    await submit(review);
    await wait(".delivery-escalation", row => row.textContent.includes("Проверено, подходящих проблем нет"));
    find(".period-actions .gantt-tool-accent").click();
    const snapshot = await wait(".period-snapshots", el => !!el.value);
    check(!find(".period-edit") && !find(".delivery-escalation"), "Snapshot exposes hidden content or editors");
    change(snapshot,"");
    await wait(".period-actions");
    (await wait("[data-control=present]")).click();
    return;
  }
  check(all(".delivery-objective").length === 3 && all(".delivery-card").length === 6, "Missing goals");
  check(!find(".delivery-fragment"),"Unreviewed issue projected");
  for (const goal of data.goals) {
    placed(goal.first,data.agreed);
    placed(goal.second,data.proposed);
    const card = find(kr(goal.first));
    check(card.querySelector(".metric-fact").textContent.includes("3 шт.") &&
          card.querySelector(".metric-threshold").textContent.includes("≥4 шт."), "Missing metric");
    card.querySelector("summary.metric-caption").click();
    check(card.querySelector(".metric-proof .gantt-evidence a[href*='/source/']"), "No metric source");
    const form = await edit(goal.second);
    check(form.querySelector(".delivery-proposal .gantt-evidence"),"Proposal has no source");
    form.querySelector("[data-control=confirm-month]").click();
    await wait(kr(goal.second)+" .period-outcome-edit",btn => !btn.textContent.includes("На подтверждении"));
    placed(goal.second,data.proposed);
  }
  const month = find(".metric-window");
  change(month,data.agreed);
  await wait(".metric-window", el => el !== month && el.value === data.agreed);
  placed(first.second,data.proposed);
  const caption = find(kr(first.first)+" .metric-caption").textContent;
  find("[data-control=chart]").click();
  const button = id => '.gantt-result:has([data-selection="result/' + id + '"])';
  await wait(button(first.first));
  check(find(button(first.first)+" td:first-child .metric-caption").textContent === caption,
    "Gantt and report use different captions");
  check(!find(".gantt-cell-track [data-criterion]"),"Metric on the timeline");
  check(all(".delivery-month").length === 6 && !find(".delivery-month.is-proposed"),"Gantt still showing proposal");
  const other = data.goals[2].second;
  find(button(other)+" .delivery-month").click();
  const form = await wait(".outcome-form");
  check(form.elements.dueMonth.value === data.proposed && !form.elements.due.value, "Month turned into a day");
  change(form.elements.dueMonth, data.agreed);
  await submit(form);
  await wait(button(other)+" .delivery-month", el => el.textContent === find(button(first.first)+" .delivery-month")?.textContent);
  await changeTask({find, wait, change, first, data, source, submit, placed, check});
  await wait(kr(other));
  placed(other,data.agreed);
}

const [portFile,url,raw] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);
const size = width => command("Emulation.setDeviceMetricsOverride",{width,height:860,deviceScaleFactor:1,mobile:width < 700});
const run = async phase => {
  const result = await command("Runtime.evaluate", {expression:'(' + dashboard + ')(' + raw + ',"' + phase + '",' + changeTask + ')',awaitPromise:true});
  assert.ok(!result.exceptionDetails, result.exceptionDetails?.exception?.description);
};
try {
  await size(1366);
  await command("Page.navigate",{url});
  await run("months");
  await run("issue");
  await run("present");
  await assertViewportWidth(command,1366);
  await command("Emulation.setEmulatedMedia",{media:"print"});
  await run("present");
  await command("Emulation.setEmulatedMedia",{media:"screen"});
  await command("Input.dispatchKeyEvent",{type:"keyDown",key:"Escape",windowsVirtualKeyCode:27});
  await run("transfer");
  await size(390);
  const en = new URL(url);
  en.searchParams.set("lang","en");
  await command("Page.navigate",{url:en.href});
  await run("en");
  await assertViewportWidth(command,390);
  assert.deepEqual(diagnostics,[]);
} finally { await close(); }
