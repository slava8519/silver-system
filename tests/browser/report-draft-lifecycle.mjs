import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [portFile, url] = process.argv.slice(2);
const origin = new URL(url).origin;
const {command, close} = await connectPage(portFile);

async function read(fn, ...args) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {
    expression:"(" + fn + ")(..." + JSON.stringify(args) + ")", returnByValue:true, awaitPromise:true
  });
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

async function wait(fn, ...args) {
  const end = Date.now() + 10000;
  do {
    const result = await read(fn, ...args);
    if (result) return result;
    await delay(25);
  } while (Date.now() < end);
  throw Error("Timed out waiting for " + fn + " at " + await read(() => location.hash + " " + document.querySelector("main")?.innerText.slice(-350)));
}

const ready = () => document.querySelector('.report-form button[type=submit]') && !document.querySelector('main[aria-busy]');
const values = () => ["title", "body"].map(name => document.querySelector('.report-form [name='+ name +']').value);

async function navigate(hash) {
  if (await read(() => location.hash) === hash) return;
  await read(() => { window.previousPage = document.querySelector("main")?.firstElementChild; });
  await command("Page.navigate", {url:origin+"/"+hash});
  await wait(h => location.hash === h && document.querySelector("main")?.firstElementChild
    && document.querySelector("main").firstElementChild !== window.previousPage && !document.querySelector("main[aria-busy]"), hash);
}

async function enter(title, body) {
  for (const [name, text] of Object.entries({title, body})) {
    await read(n => {
      const field = document.querySelector(n === "body" ? ".report-form .markdown-live" : ".report-form [name=title]");
      field.focus();
      if (field.isContentEditable) getSelection().selectAllChildren(field);
      else field.select();
    }, name);
    await command("Input.insertText", {text});
  }
  assert.deepEqual(await read(values), [title, body]);
}

async function reload() {
  const old = await read(() => performance.timeOrigin);
  await command("Page.reload", {ignoreCache:true});
  await wait(t => performance.timeOrigin !== t, old);
  await wait(ready);
}

async function catalogAndBack() {
  await read(() => document.querySelector('#workspace-nav [href="#reports"]').click());
  await wait(() => location.hash === "#reports" && !document.querySelector(".report-form"));
  await read(() => history.back());
  await wait(ready);
}

async function testEarlyInput(width, leave) {
  // A distinct origin-relative route keeps the independent drafts in this tab apart.
  const template = leave === "back" ? "free-report" : "weekly-direction";
  await navigate("#reports");
  await wait(() => location.hash === "#reports" && !document.querySelector("main[aria-busy]"));
  await read(() => {
    const original = window.fetch;
    window.fetch = async (...args) => {
      const result = await original(...args);
      if (String(args[0]).includes("/api/reports/template?")) {
        window.fetch = original;
        await new Promise(resolve => { window.releaseRules = resolve; });
      }
      return result;
    };
  });
  await command("Page.navigate", {url:origin+"/#reports/new?template="+template});
  await wait(() => window.releaseRules && document.querySelector('.report-form [name=body]'));
  const title = "Ранний ввод " + width + " " + leave, body = "Проверенная запись " + Date.now();
  await enter(title, body);
  if (leave === "reload") await reload();
  else {
    await catalogAndBack();
    await read(() => window.releaseRules());
  }
  assert.deepEqual(await read(values), [title, body]);
  return {width, leave, titleAndBodyRestored:true};
}

async function testLateResponse(width, scenario) {
  const change = scenario === "changed";
  await navigate("#reports/new");
  await wait(() => location.hash === "#reports/new" && document.querySelector(".report-prompt") && !document.querySelector("main[aria-busy]"));
  const title = "Проверка ответа " + Date.now(), body = "Первый текст " + width;
  await enter(title, body);
  await read(() => {
    const original = window.fetch;
    window.fetch = async (...args) => {
      const result = await original(...args);
      if (String(args[0]).endsWith("/api/reports/issue") && args[1]?.method === "POST") {
        window.fetch = original;
        window.writtenIssue = await result.clone().json();
        await new Promise(resolve => { window.releaseSave = resolve; });
      }
      return result;
    };
    window.sentButton = document.querySelector('.report-form button[type=submit]');
    window.sentButton.click();
  });
  const written = await wait(() => window.releaseSave && window.writtenIssue);
  assert.equal(written.editorialStatus, "draft");
  if (change) await delay(2000);
  const pending = await read(() => ({
    text:document.querySelector('.report-form [role=status].report-status').innerText,
    buttonsDisabled:[...document.querySelectorAll('.report-form button[type=submit]')].every(b => b.disabled),
    visible:document.querySelector('.report-form [role=status].report-status').checkVisibility()
  }));
  assert.match(pending.text, /Сохраняем черновик/);
  assert.ok(pending.buttonsDisabled && pending.visible);
  const ax = await command("Accessibility.getFullAXTree");
  assert.ok(ax.nodes.some(n => !n.ignored && n.name?.value?.includes("Сохраняем черновик")));
  const revised = [title+" после возврата", body+" с правкой"];
  if (scenario !== "unchanged") await catalogAndBack();
  if (change) await enter(...revised);
  await read(() => window.releaseSave());
  await wait(() => !window.sentButton.disabled);
  if (change) {
    await reload();
    assert.deepEqual(await read(values), revised);
    await read(() => document.querySelector('.report-form button[type=submit]').click());
  }
  if (scenario === "returned") {
    await reload();
  } else {
    await wait(() => location.hash.startsWith("#reports/issue?id=") && !document.querySelector("main[aria-busy]"));
    assert.equal(new URLSearchParams((await read(() => location.hash)).split("?")[1]).get("id"), written.id);
    await navigate("#reports/new");
    await wait(ready);
  }
  assert.equal((await read(values))[0], "");
  return {width, scenario, id:written.id, path:written.path, persistedBody:change ? revised[1] : body,
    status:written.editorialStatus, pending, accessibleStatus:true, newerEditsRestoredAndSaved:change, submittedDraftCleared:true};
}

async function unavailableSeries() {
  await navigate("#reports/new?series=missing-series");
  await wait(ready);
  await enter("Проверка серии", "Сохранить текст до выбора серии");
  await reload();
  assert.equal(await read(() => document.querySelector('.report-form [name=seriesId]').value), "missing-series");
  await read(() => document.querySelector('.report-form button[type=submit]').click());
  await wait(() => document.querySelector(".report-feedback").innerText.includes("Серия недоступна"));
  assert.equal(await read(() => document.querySelector(".report-prompt").checkVisibility()), false);
  await read(() => {
    const select = document.querySelector('.report-form [name=seriesId]');
    select.value = "";
    select.dispatchEvent(new Event("change", {bubbles:true}));
  });
  await wait(() => document.querySelector(".report-prompt").checkVisibility());
  assert.deepEqual(await read(values), ["Проверка серии", "Сохранить текст до выбора серии"]);
}

try {
  const early = [], saved = [];
  for (const width of [390,1366]) {
    await command("Emulation.setDeviceMetricsOverride", {width,height:844,deviceScaleFactor:1,mobile:width<600});
    for (const leave of ["back","reload"]) early.push(await testEarlyInput(width, leave));
    for (const scenario of ["changed","returned","unchanged"]) saved.push(await testLateResponse(width, scenario));
  }
  await unavailableSeries();
  console.log(JSON.stringify({early, saved}));
} finally {
  await close();
}
