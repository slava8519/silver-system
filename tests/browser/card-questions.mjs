import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {setTimeout as delay} from "node:timers/promises";
import {assertViewportWidth, connectPage} from "./chromium.mjs";

const [portFile, url, data] = process.argv.slice(2);
const {scenario, id: initialId, plans, reason, sources, ownerUrl, cli: [python, ...args]} = JSON.parse(data);
const [target, note] = sources;
const forecast = scenario === "forecast";
const value = forecast ? "2026-12-23" : note.quote;
let id = initialId;
let card = `article.card-question[data-id="${id}"]`;
const tab = '.inbox-nav a[href="#inbox?view=triage"]';
const first = forecast ? "Уточняю дату." : "Пока оставьте пробу А.";
const correction = forecast ? "Исправьте только прогноз на 23 декабря." :
  "Сверила протокол. Обновите «Коротко» по итогам отбора.";
const {command, diagnostics, close} = await connectPage(portFile);

function cli(argv, payload) {
  return JSON.parse(execFileSync(python, [...args, ...argv], {encoding:"utf8", input:JSON.stringify(payload)}));
}

async function evaluate(expression) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {expression, returnByValue:true});
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

async function until(expression) {
  const end = Date.now() + 8000;
  do {
    if (await evaluate(expression)) return;
    await delay(35);
  } while (Date.now() < end);
  throw Error(expression + " · " + await evaluate("document.body.innerText.slice(-1600)") + diagnostics.join(" "));
}

const find = selector => `document.querySelector(${JSON.stringify(selector)})`;
const status = value => until(`${find(card + '[data-status="' + value + '"]')}?.getClientRects().length`);
async function click(selector) {
  await until(`${find(selector)}?.getClientRects().length && !${find(selector)}.disabled`);
  await evaluate(`${find(selector)}.click()`);
}
const act = action => click(`${card} [data-action="${action}"]`);

async function field(name, value) {
  const control = find(`${card} [name="${name}"]`);
  await until(`${control}?.getClientRects().length`);
  await evaluate(`(() => {
    const input = ${control};
    input.value = ${JSON.stringify(value)};
    input.dispatchEvent(new Event("input", {bubbles:true}));
    input.dispatchEvent(new Event("change", {bubbles:true}));
  })()`);
}

async function inspectSources() {
  assert.ok((await evaluate(find(card) + ".innerText")).includes(reason));
  assert.equal(await evaluate(`${find(card)}.querySelectorAll(".card-question-source").length`), 2);
  for (const source of sources) {
    const task = forecast && source.id === target.id;
    const prefix = task ? "/source/" : "#record/";
    const link = `${card} .card-question-source a[href^="${prefix}${source.id}?"]`;
    const quote = await evaluate(`${find(link)}.closest(".card-question-source").querySelector("blockquote").innerText`);
    assert.equal(quote.trim(), source.quote);
    await click(link);
    const line = find(task ? "#cited-line.highlight" : ".record-source[open] .source-line.highlight");
    await until(`${line}?.getClientRects().length`);
    const route = new URLSearchParams((await evaluate(task ? "location.search" : "location.hash")).split("?")[1]);
    if (task) assert.equal(route.get("kind"), "task");
    else assert.equal(route.get("revision"), source.revision);
    assert.equal(await evaluate(`${line}.querySelector(".line-number").innerText`), String(source.line));
    assert.ok((await evaluate(`${line}.querySelector(".line-text").innerText`)).includes(source.quote));
    await evaluate("history.back()");
    await status("open");
  }
}

async function revisit() {
  const materials = '.inbox-nav a[href="#inbox"]';
  await click(materials);
  await until(`${find(materials)}?.getAttribute("aria-current") === "page"`);
  await click(tab);
}

async function saveAndCorrect() {
  await act("defer");
  await status("deferred");
  assert.equal(cli(["inbox-new"]).total, 0);
  await revisit();
  await status("deferred");
  await act("resume");
  await status("open");
  await field("clarification", first);
  await act("answer");
  await status("ready");
  const [previous] = cli(["inbox-new"]).items;
  assert.equal(previous.clarification, first);
  if (forecast) {
    const text = "Нужна точная дата прогноза.";
    cli(["inbox-apply"], {card_question:id, revision:previous.revision, action:"review", text});
    assert.equal(cli(["inbox-new"]).total, 0);
    await revisit();
    await status("open");
    assert.ok((await evaluate(find(card) + ".innerText")).includes(text));
  } else {
    await act("edit");
  }
  await field("clarification", correction);
  await field("change", scenario + ":" + target.id);
  await field("value", value);
  await act("answer");
  await status("ready");
  await until(`${find(card)}.innerText.includes(${JSON.stringify(correction)})`);
  return previous.revision;
}

function applyNextReview(previousRevision) {
  assert.equal(cli(["inbox"]).total, 0);
  const review = cli(["inbox-new"]);
  assert.equal(review.total, 1);
  const [answer] = review.items;
  assert.equal(answer.id, id);
  assert.equal(answer.kind, "card_question");
  assert.equal(answer.status, "ready");
  assert.equal(answer.clarification, correction);
  assert.notEqual(answer.revision, previousRevision);
  for (const source of sources) {
    const read = forecast && source.id === target.id ? ["task-show", source.id] : ["show", source.id, "--brief"];
    assert.equal(cli(read).revision, source.revision);
  }
  assert.deepEqual(answer.change, {action:scenario, target:target.id, value});
  const request = {card_question:id, revision:answer.revision, action:scenario};
  assert.equal(cli(["inbox-apply"], request).status, "resolved");
  assert.equal(cli(["inbox-apply"], request).replayed, true);
  assert.equal(cli(["inbox-new"]).total, 0);
}

async function checkHistory() {
  await revisit();
  await click('a[href="#inbox?view=triage&resolved=1"]');
  await status("resolved");
  const outcome = await evaluate(find(card + " .card-question-outcome") + ".innerText");
  assert.ok(outcome.includes(value), outcome);
  const history = card + " details.card-question-history";
  if (!await evaluate(find(history) + ".open")) await click(history + " summary");
  const events = await evaluate(find(history) + ".innerText");
  assert.ok(events.includes(first) && events.includes(correction), events);
  const href = forecast ? `href^="/source/${target.id}?"` : `href="#record/${target.id}"`;
  const link = `${card} .card-question-source a[${href}]`;
  const before = await evaluate(`${find(link)}.closest(".card-question-source").querySelector("blockquote").innerText`);
  assert.equal(before.trim(), target.quote);
  await click(link);
  const result = find(forecast ? "#cited-line.highlight .line-text" : ".record-panel");
  await until(`${result}?.innerText.includes(${JSON.stringify(value)})`);
  await evaluate("history.back()");
  await status("resolved");
}

async function checkStaleAnswer() {
  const answer = "Видела ключ в красном чехле.";
  await field("clarification", answer);
  await act("answer");
  await status("ready");
  assert.equal(cli(["inbox-new"]).items[0].clarification, answer);
  cli(["update", note.id, "--revision", note.revision, "--body", "Чехол уже пуст."]);
  assert.equal(cli(["inbox-new"]).total, 0);
  await revisit();
  await status("stale");
  assert.equal(await evaluate(`${find(card)}.querySelectorAll("form, .card-question-source").length`), 0);
  const hidden = [reason, answer, ...sources.map(source => source.quote)];
  const text = await evaluate(find(card) + ".textContent");
  for (const original of hidden) assert.ok(!text.includes(original), text);
  await act("close");
  await act("cancel");
  await status("stale");
  await act("close");
  await act("confirm-close");
  await status("resolved");
  const history = await evaluate(find(card) + ".textContent");
  for (const original of hidden) assert.ok(!history.includes(original), history);
}

const planHash = plan => "#plan/" + plan + "?task=" + target.id;
async function openPlan(plan) {
  await command("Page.navigate", {url: url.split("#")[0] + planHash(plan)});
  await until(`location.hash === ${JSON.stringify(planHash(plan))} && document.querySelector("main#content:not([aria-busy=true]) .gantt-date-actions")`);
}

function checkPlans(expected) {
  assert.equal(plans.length, 2);
  for (const plan of plans) {
    const [row] = cli(["plan-show", plan, "--task", target.id]).items;
    assert.deepEqual([row.forecast, row.due, row.completed], [expected, "2026-12-21", null]);
  }
}

async function manualForecast() {
  await command("Emulation.setDeviceMetricsOverride", {width:1366, height:760, deviceScaleFactor:1, mobile:false});
  await openPlan(plans[0]);
  await click(".gantt-date-actions button:first-child");
  const dialog = "dialog.editor-dialog[open]";
  await until(`${find(dialog)}?.querySelector("select[name=field]")`);
  await evaluate(`(() => {
    const form = ${find(dialog)}.querySelector("form");
    form.elements.field.value = "forecast";
    form.elements.field.dispatchEvent(new Event("change", {bubbles:true}));
    form.elements.value.value = "2026-12-19";
    form.elements.reason.value = "Окно стенда подтверждено.";
    form.elements.value.dispatchEvent(new Event("input", {bubbles:true}));
    form.requestSubmit();
  })()`);
  for (const title of ["Запуск Маяка", "План недели"]) {
    await until(`${find(".gantt-date-preview")}?.innerText.includes("${title}")`);
  }
  await evaluate(`${find(dialog)}.querySelector("form").requestSubmit()`);
  await until(`!${find(dialog)} && document.querySelector(".gantt-inspector")?.innerText.includes("19 дек")`);
  checkPlans("2026-12-19");
  const change = cli(["gantt-feedback", "--plan", plans[1]]).items.find(row => row.id === target.id);
  assert.equal(change.forecast, "2026-12-19");
  assert.equal(cli(["inbox-new"]).total, 0);
  const task = cli(["task-show", target.id]);
  Object.assign(target, {line:task.forecastLine, quote:task.forecast, revision:task.revision});
  id = cli(["inbox-triage", "--ask"], {reason, sources}).id;
  card = `article.card-question[data-id="${id}"]`;
}

async function inspectUpdatedPlans() {
  await command("Emulation.setDeviceMetricsOverride", {width:1366, height:760, deviceScaleFactor:1, mobile:false});
  checkPlans(value);
  for (const plan of plans) {
    await openPlan(plan);
    await until('document.querySelector(".gantt-inspector")?.innerText.includes("23 дек")');
    assert.ok(await evaluate('document.querySelector(".gantt-inspector").innerText.includes("21 дек")'));
  }
  const [unread] = cli(["gantt-feedback"]).items;
  assert.equal(unread.forecast, value);
  assert.equal(cli(["inbox-new"]).total, 0);
  assert.equal(cli(["gantt-reviewed", unread.id, unread.token]).changed, true);
  assert.equal(cli(["gantt-feedback"]).total, 0);
  const [review] = cli(["inbox-triage", "--resolved"]).items;
  assert.equal(review.clarification, correction);
  assert.equal(review.outcome.text, value);
}

try {
  if (ownerUrl) {
    await command("Page.navigate", {url: ownerUrl});
    await until("document.querySelector('meta[name=\"brain-vault\"]')?.dataset.owner === '1'");
  }
  if (forecast) await manualForecast();
  await command("Page.navigate", {url});
  await click(tab + ".has-questions");
  await status("open");
  await inspectSources();
  await command("Emulation.setDeviceMetricsOverride", {width:390, height:844, deviceScaleFactor:1, mobile:true});
  await assertViewportWidth(command, 390);
  if (scenario === "stale") {
    await checkStaleAnswer();
  } else {
    const previousRevision = await saveAndCorrect();
    await assertViewportWidth(command, 390);
    applyNextReview(previousRevision);
    await checkHistory();
  }
  await assertViewportWidth(command, 390);
  if (forecast) await inspectUpdatedPlans();
  assert.deepEqual(diagnostics, []);
} finally {
  await close();
}
