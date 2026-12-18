import assert from "node:assert/strict";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

function helpers() {
  async function until(fn, label) {
    for (let count = 0; count < 140; count++) {
      const match = fn();
      if (match) return match;
      await new Promise(resolve => setTimeout(resolve, 35));
    }
    throw Error(label + "\n" + document.body.innerText);
  }
  const find = (selector, text = "") => until(() =>
    [...document.querySelectorAll(selector)].find(el => el.textContent.includes(text) && el.getClientRects().length),
    selector + " " + text);
  const require = (condition, label) => { if (!condition) throw Error(label); };
  const set = (control, value) => {
    control.value = value;
    require(control.value === value, "Invalid choice " + value);
    for (const type of ["input", "change"]) control.dispatchEvent(new Event(type, {bubbles:true}));
  };
  const modal = "dialog[open] form";
  const submit = async (form, expected) => {
    form.requestSubmit();
    const box = await find(".gantt-date-preview", expected);
    require(!form.inert && !form.querySelector('[type=submit]').disabled, "Preview still pending");
    require(box.closest("dialog").scrollWidth <= box.closest("dialog").clientWidth, "Preview overflows");
    return box;
  };
  const apply = async form => {
    form.requestSubmit();
    await until(() => !form.isConnected, "Change did not save");
  };
  return {until, find, require, set, modal, submit, apply};
}

async function exercise({until, find, require, set, modal, submit, apply}, editRelations) {
  const taskName = "Замены и согласование замен";
  const literal = () => document.querySelectorAll(".okr-initiative-table th a.text-link,.okr-work-list a.text-link");
  const board = location.hash;
  (await find(".okr-expand")).click();
  const task = await find(".okr-initiative-table th", taskName);
  const link = task.querySelector("a").hash;
  const taskId = new URLSearchParams(link.split("?")[1]).get("task");
  require(taskId, "Missing task id");
  task.querySelector(".okr-row-actions summary").click();
  task.querySelector(".gantt-scope-action").click();
  const scope = await find(modal);
  set(scope.elements.reason, "Перенос на следующий квартал");
  await submit(scope, "62,25% → 83%");
  require(!task.classList.contains("okr-excluded"), "Preview changed the board");
  await apply(scope);
  const excluded = await find(".okr-initiative-table th.okr-excluded", taskName);
  excluded.querySelector(".okr-row-actions summary").click();
  excluded.querySelector(".gantt-membership").click();
  const unlink = await find(modal);
  set(unlink.elements.action, "unlink");
  set(unlink.elements.resultId, unlink.elements.resultId.options[1].value);
  const preview = await submit(unlink, "83% → 83%");
  require(preview.innerText.includes("Самовывоз") && preview.innerText.includes("25"), "Missing dependency or weight");
  await apply(unlink);
  const unlinked = await find(".okr-extra-work summary", "без связи с КР");
  unlinked.click();
  const entry = await find(".okr-work-list li", taskName);
  require(entry.textContent.includes("Вне расчёта"), "Lost a prior exclusion");
  entry.querySelector("summary").click();
  entry.querySelector(".gantt-membership").click();
  const move = await find(modal);
  set(move.elements.action, "move");
  const target = await find("select[name=targetPlanId]", "Q1 2027");
  require(!target.textContent.includes("Архив") && target.options.length === 2, "Unexpected destination");
  const next = target.options[1].value;
  set(target, next);
  await submit(move, "уже есть");
  await apply(move);
  await until(() => !entry.isConnected, "Old board not refreshed");
  require(![...literal()].some(anchor => anchor.textContent.includes(taskName)), "Task left on original board");
  await find(".okr-period-progress", "83%");
  location.hash = link;
  await find(".gantt-result .gantt-percent", "83%");
  require(!document.querySelector('tr[data-task="' + taskId + '"]'), "Task left in Q4 chart");
  location.hash = "#plan/" + next + "?task=" + taskId;
  await find(".gantt-inspector h2", taskName);
  await find(".gantt-dependencies", "Самовывоз");
  require(document.querySelectorAll('tr[data-task="' + taskId + '"]').length === 1, "Expected one Q1 row");
  for (const [field, value] of [["start", "2027-01-21"], ["baseline", "2027-02-01"]]) {
    (await find(".gantt-date-actions button", "Изменить даты")).click();
    const form = await find(modal);
    set(form.elements.field, field);
    if (field === "start") require(form.elements.value.value === "2026-12-28", "Old start is missing");
    set(form.elements.value, value);
    await submit(form, "Самовывоз");
    const facts = await find(".gantt-facts");
    await apply(form);
    await until(() => !facts.isConnected, "Dates not refreshed");
  }
  const dates = await find(".gantt-schedule-history", "Основания дат");
  require(dates.textContent.includes("Базовая дата плана") && dates.textContent.includes("Начало"),
    "Missing planned date history " + dates.textContent);
  location.hash = link;
  await find(".gantt-result .gantt-percent", "83%");
  const create = await find(".gantt-create-select");
  set(create, "task");
  const add = await find(modal);
  set(add.querySelector("input[type=search]"), "Забрать пробы");
  (await find(".okr-choice", "Забрать пробы")).click();
  await submit(add, "Забрать пробы");
  await apply(add);
  await find(".gantt-inspector h2", "Забрать пробы");
  const extraId = new URLSearchParams(location.hash.split("?")[1]).get("task");
  await editRelations({until, find, require, set, modal, submit, apply});
  (await find(".gantt-membership")).click();
  const attach = await find(modal);
  set(attach.elements.action, "link");
  set(attach.elements.resultId, attach.elements.resultId.options[1].value);
  await submit(attach, "Без веса");
  const old = await find(".gantt-inspector");
  await apply(attach);
  await until(() => !old.isConnected, "Link not refreshed");
  location.hash = board;
  const toggle = await find(".okr-expand");
  if (toggle.getAttribute("aria-expanded") !== "true") toggle.click();
  (await find(".okr-inline-panel .okr-editor", "Изменить вес")).click();
  const weight = await find(modal);
  set(weight.elements.taskId, extraId);
  set(weight.elements.weight, "0.25");
  await submit(weight, "62,25%");
  set(weight.elements.weight, "0.2");
  require(!weight.querySelector(".gantt-plan-preview").textContent, "Preview not invalidated");
  set(weight.elements.weight, "0.25");
  await submit(weight, "62,25%");
  await apply(weight);
  await find(".okr-period-progress", "62,25%");
  location.hash = (await find(".okr-initiative-table th a", "Забрать пробы")).hash;
  await find(".gantt-inspector h2", "Забрать пробы");
  (await find(".gantt-initiative-more summary", "Даты, связи")).click();
  (await find(".gantt-membership")).click();
  const transfer = await find(modal);
  set(transfer.elements.action, "move");
  set(await find("select[name=targetPlanId]", "Q1 2027"), next);
  await submit(transfer, "62,25% → 83%");
  await apply(transfer);
  await find(".gantt-result .gantt-percent", "83%");
  location.hash = "#plan/" + next + "?task=" + extraId;
  await find(".gantt-inspector h2", "Забрать пробы");
  (await find(".gantt-membership")).click();
  const remove = await find(modal);
  set(remove.elements.action, "remove");
  await submit(remove, "Забрать пробы");
  await apply(remove);
  await until(() => !document.querySelector(".gantt-inspector"), "Removed task remains selected");
  require(!document.querySelector(".gantt-board").innerText.includes("Забрать пробы"), "Removed task in chart");
}

async function editRelations({until, find, require, set, modal, submit, apply}) {
  for (const [label, warning] of [["Добавить предшественника", "Связь появится"], ["Убрать связь", "Связь исчезнет"]]) {
    const panel = await find(".gantt-dependencies");
    (await find(".gantt-dependencies button", label)).click();
    const form = await find(modal);
    set(form.elements.predecessor, form.elements.predecessor.options[1].value);
    const preview = await find(".gantt-date-preview", warning);
    require(preview.innerText.includes("Доставка"), "Unexpected predecessor");
    await apply(form);
    await until(() => !panel.isConnected, "Dependencies did not refresh");
  }
  (await find(".gantt-membership")).click();
  const nesting = await find(modal);
  set(nesting.elements.action, "parent");
  set(nesting.elements.parentId, nesting.elements.parentId.options[1].value);
  await submit(nesting, "83% → 83%");
  await apply(nesting);
  await find(".gantt-member-back", "Доставка");
  (await find(".gantt-member-remove")).click();
  const detach = await find(modal);
  await submit(detach, "83% → 83%");
  await apply(detach);
  await until(() => !document.querySelector(".gantt-member-back"), "Task still nested");
}

const [portFile, url] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);
try {
  await command("Emulation.setDeviceMetricsOverride", {width:1366, height:844, deviceScaleFactor:1, mobile:false});
  await command("Page.navigate", {url});
  const {exceptionDetails} = await command("Runtime.evaluate", {expression:`(${exercise})((${helpers})(), ${editRelations})`, awaitPromise:true});
  assert.ok(!exceptionDetails, exceptionDetails?.exception?.description || exceptionDetails?.text);
  await assertViewportWidth(command, 1366);
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
