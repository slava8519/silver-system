import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [portFile, url] = process.argv.slice(2);
const origin = new URL(url).origin;
const {command, diagnostics, close} = await connectPage(portFile);

async function read(fn, ...args) {
  const result = await command("Runtime.evaluate", {
    expression:"(" + fn + ")(..." + JSON.stringify(args) + ")", returnByValue:true, awaitPromise:true
  });
  if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
  return result.result.value;
}

async function until(fn, ...args) {
  const end = Date.now() + 8000;
  do {
    const value = await read(fn, ...args);
    if (value) return value;
    await delay(30);
  } while (Date.now() < end);
  throw Error("Timed out waiting for " + fn + " at " + await read(() => location.hash));
}

async function button(text) {
  await read(text => [...document.querySelectorAll(".report-source-editor button")].find(el => el.textContent === text).click(), text);
}

async function set(selector, value) {
  await read((s, v) => {
    const el = document.querySelector(s);
    el.value = v;
    el.dispatchEvent(new Event(el.tagName === "SELECT" ? "change" : "input", {bubbles:true}));
  }, selector, value);
}

async function form() {
  await until(() => location.hash === "#reports/new" && document.querySelector(".report-form button[type=submit]") && !document.querySelector("main[aria-busy]"));
}

async function reload() {
  const previous = await read(() => performance.timeOrigin);
  await command("Page.reload", {ignoreCache:true});
  await until(old => performance.timeOrigin !== old, previous);
  await form();
}

async function goBack() {
  await read(() => document.querySelector('#workspace-nav [href="#reports"]').click());
  await until(() => location.hash === "#reports" && !document.querySelector(".report-form"));
  await read(() => history.back());
  await form();
}

async function request(route, data) {
  const response = await fetch(origin + "/api/" + route, data && {
    method:"POST", headers:{"X-Brain-Vault":(await (await fetch(origin + "/api/planning-vault")).json()).binding,
    Origin:origin,"Content-Type":"application/json"}, body:JSON.stringify(data)
  });
  assert.ok(response.ok, await response.clone().text());
  return response.json();
}

async function save() {
  await read(() => document.querySelector(".report-form").requestSubmit());
  await until(() => location.hash.startsWith("#reports/issue?") && !document.querySelector(".report-form") && !document.querySelector("main[aria-busy]"));
  const id = await read(() => new URLSearchParams(location.hash.split("?")[1]).get("id"));
  return request("reports/issue?id=" + id);
}

const getManual = () => [...document.querySelectorAll(".report-source-fields input")].map(el => el.value);
const getPicker = () => [...document.querySelectorAll(".report-source-fields input, .report-source-fields select, .report-source-fields textarea")]
  .map(el => el.tagName === "SELECT" ? el.selectedOptions[0]?.textContent : el.value);
async function requirePending() {
  await read(() => document.querySelector(".report-form").requestSubmit());
  await until(() => document.querySelector(".report-feedback")?.textContent.includes("Приложите выбранный источник"));
  assert.equal(await read(() => location.hash), "#reports/new");
}

const title = "Проверка источника " + Date.now();
const sourceText = "Измерение подтверждено протоколом.";
const quote = "подтверждено протоколом";
const claim = "Результат проверки";
try {
  const record = await request("records/create", {type:"note",title,body:sourceText});
  const lines = await request("plan/okr-source-lines?" + new URLSearchParams({id:record.id,match:sourceText}));
  const [line] = lines.items;
  await command("Page.navigate", {url:origin + "/#reports/new"});
  await form();
  await set('[name="title"]', title + " вручную");
  await set('[name="body"]', "Подтверждение приложено.");
  await button("Добавить источник");
  await button("Указать путь и строку вручную");
  const manual = [record.path, String(line.line), quote, claim];
  await read(values => {
    const fields = document.querySelectorAll(".report-source-fields input");
    values.forEach((value, i) => { fields[i].value = value; fields[i].dispatchEvent(new Event("input", {bubbles:true})); });
  }, manual);
  await requirePending();
  await goBack();
  assert.deepEqual(await read(getManual), manual);
  await reload();
  assert.deepEqual(await read(getManual), manual);
  await requirePending();
  await button("Приложить источник");
  await reload();
  assert.equal(await read(() => document.querySelectorAll(".report-source-editor li").length), 1);
  const first = await save();
  assert.equal(first.sources.length, 1);
  assert.deepEqual([first.sources[0].path, String(first.sources[0].line), first.sources[0].quote, first.sources[0].claim], manual);

  await command("Page.navigate", {url:origin + "/#reports/new"});
  await form();
  await set('[name="title"]', title + " из списка");
  await set('[name="body"]', "Основание добавлено из поиска.");
  await button("Добавить источник");
  const files = ".okr-proof-step:first-of-type", rows = ".okr-proof-step:nth-of-type(2)";
  await set(files + " input", title);
  await until(query => [...document.querySelectorAll(".okr-proof-step:first-of-type select:enabled option")].some(el => el.textContent.includes(query)), title);
  await set(files + " select", "0");
  await set(rows + " input", "подтверждено");
  await until(() => document.querySelector(".okr-proof-step:nth-of-type(2) select option[value='0']") && !document.querySelector(".okr-proof-step:nth-of-type(2) select").disabled);
  await set(rows + " select", "0");
  await set(".okr-proof-picker textarea", quote);
  await set(".report-source-fields > label input", claim);
  const selected = await read(getPicker);
  assert.equal(selected[0], title);
  assert.ok(selected[1].includes(record.path));
  assert.deepEqual(selected.slice(-2), [quote, claim]);
  await goBack();
  await until(() => document.querySelectorAll(".okr-proof-step select:enabled").length === 2);
  assert.deepEqual(await read(getPicker), selected);
  await reload();
  await until(() => document.querySelectorAll(".okr-proof-step select:enabled").length === 2);
  assert.deepEqual(await read(getPicker), selected);
  await requirePending();
  await button("Приложить источник");
  const picked = await save();
  assert.equal(picked.sources.length, 1);
  assert.deepEqual([picked.sources[0].path, String(picked.sources[0].line), picked.sources[0].quote, picked.sources[0].claim], manual);

  await command("Page.navigate", {url:origin + "/#reports/new"});
  await form();
  await set('[name="title"]', title + " после отмены");
  await set('[name="body"]', "Автор отменил выбор источника.");
  await button("Добавить источник");
  await button("Отмена");
  await reload();
  assert.equal(await read(() => !!document.querySelector(".report-source-fields")), false);
  const cancelled = await save();
  assert.equal(cancelled.sources.length, 0);
  assert.deepEqual(diagnostics, []);
  console.log(JSON.stringify({manual, selected, restoredAfterBackAndReload:true, blockedWhilePending:true,
    reports:[first,picked,cancelled].map(r => ({id:r.id,path:r.path,sources:r.sources.length}))}));
} finally {
  await close();
}
