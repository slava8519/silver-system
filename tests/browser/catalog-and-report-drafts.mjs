import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [portFile, url] = process.argv.slice(2);
const origin = new URL(url).origin;
const {command, diagnostics, close} = await connectPage(portFile);
const inputForm = ".report-form button[type=submit]";
const results = [];

async function read(fn, ...args) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {
    expression: "(" + fn + ")(..." + JSON.stringify(args) + ")", returnByValue:true, awaitPromise:true
  });
  if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

async function until(fn, ...args) {
  const deadline = Date.now() + 7_000;
  do {
    const value = await read(fn, ...args);
    if (value) return value;
    await delay(30);
  } while (Date.now() < deadline);
  const state = await read(() => {
    const last = performance.getEntriesByType("resource").filter(row => row.name.includes("/api/reports/")).at(-1);
    return {route:location.hash, lastRequest:last?.name, httpStatus:last?.responseStatus,
      feedback:document.querySelector(".report-feedback")?.innerText,
      rules:document.querySelector(".report-instructions")?.textContent};
  });
  throw Error("Timed out waiting for " + fn + ": " + JSON.stringify(state));
}

async function navigate(hash, selector) {
  await read(h => { window.previousCatalogPage = location.hash === h ? null : document.querySelector("main")?.firstElementChild; }, hash);
  await command("Page.navigate", {url:origin + "/" + hash});
  await until((h, s) => location.hash === h && document.querySelector(s) && !document.querySelector("main[aria-busy]")
    && document.querySelector("main")?.firstElementChild !== window.previousCatalogPage, hash, selector);
}

async function set(selector, value) {
  await read((s, v) => {
    const field = document.querySelector(s);
    if (!field) throw Error("Missing field " + s + " at " + location.hash);
    field.value = v;
    field.dispatchEvent(new Event("input", {bubbles:true}));
    field.dispatchEvent(new Event("change", {bubbles:true}));
  }, selector, value);
}

async function click(selector) {
  await read(s => document.querySelector(s).click(), selector);
}

async function request(path, payload) {
  const response = await fetch(origin + "/api/" + path, payload && {
    method:"POST", headers:{"X-Brain-Vault":(await (await fetch(origin + "/api/planning-vault")).json()).binding,
    "Content-Type":"application/json", Origin:origin}, body:JSON.stringify(payload)
  });
  const data = await response.json();
  assert.ok(response.ok, JSON.stringify(data));
  return data;
}

async function verifyDraft(route, changed) {
  await navigate(route, inputForm);
  const fields = () => Object.fromEntries(Array.from(document.querySelectorAll(".report-form [name]"), el => [el.name, el.value]));
  for (const [name, value] of Object.entries(changed)) await set(`.report-form [name="${name}"]`, value);
  const scope = route === "#reports/new" ? ".report-prompt input" : null;
  if (scope) await set(scope, "Команда поддержки");
  const expected = await read(fields);
  for (const [name, value] of Object.entries(changed)) assert.equal(expected[name], value);
  if (scope) {
    const oneSeries = await read(() => document.querySelector('[name="seriesId"] option[value]:not([value=""])').value);
    await set('[name="seriesId"]', oneSeries);
    await until(() => {
      const rules = document.querySelector(".report-instructions a");
      return rules && new URLSearchParams(rules.hash.split("?")[1]).get("id") === document.querySelector('[name="templateId"]').value;
    });
    // Leave while the restored one-off template is in flight, as on a slower vault.
    await read(() => {
      const original = window.fetch;
      window.fetch = async (...args) => {
        if (!String(args[0]).startsWith("/api/reports/template?")) return original(...args);
        window.fetch = original;
        const response = await original(...args);
        await new Promise(resolve => { window.releaseTemplate = resolve; });
        return response;
      };
    });
    await set('[name="seriesId"]', "");
    await until(() => typeof window.releaseTemplate === "function");
    await until(() => !document.querySelector('[name="start"]').readOnly);
    assert.deepEqual(await read(fields), expected);
  }
  await click('#workspace-nav [href="#reports"]');
  await until(() => !document.querySelector(".report-form"));
  if (scope) await read(() => { window.releaseTemplate(); delete window.releaseTemplate; });
  await read(() => history.back());
  await until(s => document.querySelector(s), inputForm);
  assert.deepEqual(await read(fields), expected);
  if (scope) assert.equal(await read(s => document.querySelector(s).value, scope), "Команда поддержки");
  const generation = await read(() => performance.timeOrigin);
  await command("Page.reload", {ignoreCache:true});
  await until((g, s) => performance.timeOrigin !== g && document.querySelector(s), generation, inputForm);
  assert.deepEqual(await read(fields), expected);
  if (scope) assert.equal(await read(s => document.querySelector(s).value, scope), "Команда поддержки");
  await read(() => document.querySelector(".report-form").requestSubmit());
  await until(h => location.hash !== h && !document.querySelector(".report-form") && !document.querySelector("main[aria-busy]"), route);
  const saved = locationHashId(await read(() => location.hash));
  assert.ok(saved);
  await navigate(route, inputForm);
  assert.equal((await read(fields)).title, "");
  if (scope) assert.equal(await read(s => document.querySelector(s).value, scope), "");
  return {changedFields:Object.keys(changed), restoredAfterBack:true, restoredAfterReload:true, saved:true, clearedAfterSave:true};
}

function locationHashId(hash) {
  return new URLSearchParams(hash.split("?")[1]).get("id");
}

async function verifyBlockedStorage(route, changed, recover) {
  const field = '.report-form [name="title"]';
  await navigate(route, inputForm);
  const point = await read(s => {
    const el = document.querySelector(s);
    el.scrollIntoView({block:"center"});
    const box = el.getBoundingClientRect();
    window.savedStorageWrite = Storage.prototype.setItem;
    Storage.prototype.setItem = () => { throw new DOMException("Storage full", "QuotaExceededError"); };
    return {x:box.x + 3, y:box.y + 3};
  }, field);
  for (const type of ["mousePressed", "mouseReleased"]) {
    await command("Input.dispatchMouseEvent", {type, ...point, button:"left", clickCount:1});
  }
  for (const [name, value] of Object.entries(changed)) await set(`.report-form [name="${name}"]`, value);
  assert.equal(await read(() => window.dispatchEvent(new Event("beforeunload", {cancelable:true}))), false);
  const generation = await read(() => performance.timeOrigin);
  const reload = command("Page.reload");
  const deadline = Date.now() + 4_000;
  for (;;) {
    try { await command("Page.handleJavaScriptDialog", {accept:false}); break; }
    catch (error) { if (Date.now() >= deadline) throw error; await delay(30); }
  }
  await reload;
  assert.equal(await read(() => performance.timeOrigin), generation);
  assert.equal(await read(s => document.querySelector(s).value, field), changed.title);
  const restore = () => read(() => { Storage.prototype.setItem = window.savedStorageWrite; });
  if (recover) {
    await restore();
    await set(field, changed.title);
    assert.equal(await read(() => window.dispatchEvent(new Event("beforeunload", {cancelable:true}))), true);
  }
  await read(() => document.querySelector(".report-form").requestSubmit());
  await until(h => location.hash !== h && !document.querySelector(".report-form") && !document.querySelector("main[aria-busy]"), route);
  const id = locationHashId(await read(() => location.hash));
  const endpoint = route.endsWith("new-series") ? "series" : "template";
  const saved = await request("reports/" + endpoint + "?id=" + id);
  for (const [name, value] of Object.entries(changed)) assert.equal(saved[name], value);
  if (!recover) await restore();
  assert.equal(await read(() => window.dispatchEvent(new Event("beforeunload", {cancelable:true}))), true);
  return {reloadCancelled:true, typedFieldsRetainedAtSave:Object.keys(changed), savedWhileStorageUnavailable:!recover};
}

async function verifyCatalog(width, direction) {
  const route = "#records?type=project&direction=" + direction;
  const title = "Берёзовый аккорд " + width + " " + Date.now();
  await navigate("#records", ".filter-row");
  if (width <= 480) {
    assert.ok(await read(() => {
      const filter = document.querySelector(".filter-row");
      return [...filter.querySelectorAll("select")].every(field => field.clientWidth >= filter.clientWidth - 4);
    }), "The active type and area must have room for their labels on phones");
  }
  await set(".filter-row select:first-of-type", "project");
  await set(".filter-row label:last-child select", direction);
  await until(h => location.hash === h, route);
  await click(".work-head a.button-primary");
  await until(() => document.querySelector(".work-editor .editor-actions"));
  assert.deepEqual(await read(() => [
    document.querySelector(".editor-property-fields select").value,
    document.querySelector(".editor-property-fields [name=direction]").value
  ]), ["project", direction]);
  await set(".work-editor [name=title]", title);
  await click(".work-editor button[type=submit]");
  const id = await until(() => location.hash.startsWith("#record/") && location.hash.slice("#record/".length));
  const saved = await request("record?id=" + id);
  assert.deepEqual([saved.title, saved.type, saved.direction], [title, "project", direction]);
  const target = '.record-row[href="#record/' + id + '"]';
  await navigate(route, target);
  const search = {};
  for (const [name, input] of [["withYo", title], ["withE", title.replace("ё", "е")]]) {
    search[name] = [];
    for (const [hash, selector, expected] of [
      ["#records", ".filter-row input[type=search]", target],
      ["#activity", ".activity-toolbar input[type=search]", '.activity-grid a[href="#project-gantt/' + id + '"]'],
      ["#map", ".rm-global input[type=search]", '.rm-content a[href="#map?id=' + id + '"]']
    ]) {
      await navigate(hash, selector);
      await set(selector, title + " xyz");
      await until(s => !document.querySelector(s), expected);
      await set(selector, input);
      await until((s, title) => [...document.querySelectorAll(s)].some(a => a.textContent.includes(title)), expected, title);
      search[name].push(hash.slice(1));
    }
  }
  // Unassigned notes remain a supported starting point, and both controls remain editable.
  await navigate("#records?type=note&direction=none", ".filter-row");
  await click(".work-head a.button-primary");
  await until(() => document.querySelector(".work-editor .editor-actions"));
  assert.deepEqual(await read(() => [document.querySelector(".editor-property-fields select").value,
    document.querySelector(".editor-property-fields [name=direction]").value]), ["note", ""]);
  await set(".editor-property-fields select", "project");
  await set(".editor-property-fields [name=direction]", direction);
  await set(".work-editor [name=title]", title + " · смена типа");
  await click(".work-editor button[type=submit]");
  const changedId = await until(() => location.hash.startsWith("#record/") && location.hash.slice("#record/".length));
  const changed = await request("record?id=" + changedId);
  assert.deepEqual([changed.type, changed.direction], ["project", direction]);
  return {storedType:saved.type, storedSelectedDirection:true, visibleInOriginalFilter:true, explicitlyChangedControlsSaved:true, search};
}

async function verifyPagination() {
  const route = "#reports/templates?origin=builtin";
  const cards = ".report-template-group .report-template-card";
  await navigate(route, cards);
  const first = await read(s => document.querySelectorAll(s).length, cards);
  assert.equal(first, 6);
  await click('.report-template-group button[aria-label^="Показать ещё"]');
  const retrospective = 'a[href="#reports/template?id=retrospective"]';
  await until(s => document.querySelector(s), retrospective);
  const expanded = await read(s => document.querySelectorAll(s).length, cards);
  assert.equal(expanded, 11);
  const point = await read(s => {
    const link = document.querySelector(s);
    link.scrollIntoView({block:"center"});
    const box = link.getBoundingClientRect();
    return {x:box.x + box.width / 2, y:box.y + box.height / 2};
  }, retrospective);
  for (const type of ["mousePressed", "mouseReleased"]) {
    await command("Input.dispatchMouseEvent", {type, ...point, button:"left", clickCount:1});
  }
  await until(() => location.hash.includes("id=retrospective") && !document.querySelector("main[aria-busy]"));
  await click("#workspace-back");
  await until((h, s) => location.hash === h && document.querySelector(s) && !document.querySelector("main[aria-busy]"), route, retrospective);
  const restored = await read(s => document.querySelectorAll(s).length, cards);
  assert.equal(restored, expanded);
  assert.equal(await read(() => document.activeElement?.hash), "#reports/template?id=retrospective");
  await until(s => {
    const box = document.querySelector(s).getBoundingClientRect();
    return box.top < innerHeight && box.bottom > 0;
  }, retrospective);
  return {initial:first, expanded, restored, focusOnRetrospective:true, selectedTemplateInViewport:true};
}

try {
  await command("Page.enable");
  const area = await request("records/create", {type:"direction",title:"Проверка каталога " + Date.now(),body:"Учебное направление"});
  for (const width of [390, 1366]) {
    await command("Emulation.setDeviceMetricsOverride", {width, height:844, deviceScaleFactor:1, mobile:width < 600});
    const suffix = width + "-" + Date.now();
    const template = await verifyDraft("#reports/edit-template", {
      title:"Новый шаблон " + suffix, audience:"Команда", guidance:"Указать вывод", body:"## Результаты проверки"
    });
    const series = await verifyDraft("#reports/new-series", {
      title:"Новая серия " + suffix, templateId:"free-report", cadence:"monthly", start:"2026-11-01"
    });
    const issue = await verifyDraft("#reports/new", {title:"Новый выпуск " + suffix, body:"Сверка выполнена.",
      templateId:"weekly-direction", start:"2026-10-01", end:"2026-10-08"});
    const blockedStorage = {
      template:await verifyBlockedStorage("#reports/edit-template", {
        title:"Шаблон при заполненном хранилище " + suffix, audience:"Участники",
        guidance:"Сверить строки", body:"## Предмет проверки"
      }, false),
      series:await verifyBlockedStorage("#reports/new-series", {
        title:"Серия при заполненном хранилище " + suffix, templateId:"weekly-direction", cadence:"weekly", start:"2026-11-01"
      }, true)
    };
    const catalog = await verifyCatalog(width, area.id);
    const pagination = await verifyPagination();
    results.push({width, template, series, issue, blockedStorage, catalog, pagination});
  }
  assert.deepEqual(diagnostics, []);
  process.stdout.write(JSON.stringify(results));
} finally {
  await close();
}
