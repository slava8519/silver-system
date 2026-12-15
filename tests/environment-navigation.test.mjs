import test from "node:test";
import assert from "node:assert/strict";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {isEnvironment, isAnalysis, userAliases, environmentsURL, newEnvironmentURL} from "../second_brain/web/shared/environment.js";
import {environmentCatalog, recordsPage} from "../second_brain/web/app/records-page.js";
import {recordPage} from "../second_brain/web/app/record-page.js";
import {parentView} from "../second_brain/web/app/workspace-navigation.js";
import {mountCommandPalette, quickCommands, searchResultRoute} from "../second_brain/web/app/command-palette.js";
import {originalURL} from "../second_brain/web/shared/note-links.js";
import {recordDocument} from "../second_brain/web/shared/record-document.js";
import {evidenceLink} from "../second_brain/web/gantt/gantt-detail-facts.js";

const directions = [
  {id:"it", type:"direction", title:"Проекты"},
  {id:"personal", type:"direction", title:"Личное"},
  {id:"perfume", type:"direction", title:"Парфюмерия"}
];
function note(id, title, direction, aliases = ["environment/v1"]) {
  return {id, type:"note", title, direction, aliases, path:"Notes/" + id + ".md",
    directionTitle: directions.find(row => row.id === direction)?.title};
}
const shop = note("shop", "Учебный магазин", "it");
const trip = note("trip", "Поездка", "personal", ["environment/v1", "Сверка"]);
const scent = note("scent", "Наблюдения за пробами", "perfume", ["Сверка", "environment/v1"]);
const decoys = [
  {...note("plain", "Правило", "it", ["environment/v10"]), body:"environment/v1"},
  note("conflict", "Два маркера", "it", ["environment/v1", "analysis/v1"]),
  note("result", "Итог", "it", ["analysis/v1", "Check"]),
  {...note("wrong-type", "Новый проект", "it"), type:"project"},
];
function fixture(doc, records, openRecord = () => {}) {
  const main = doc.createElement("main");
  doc.body.append(main);
  const data = {records:[...directions, ...records], name:"V", root:"/V"};
  const byId = new Map(data.records.map(record => [record.id, record]));
  const show = hash => {
    main.replaceChildren();
    const render = hash.startsWith("#environments") ? environmentCatalog : recordsPage;
    return render(main, {data, directions, byId, openRecord}, new URLSearchParams(hash.split("?")[1]));
  };
  return {main, show};
}

test("only notes with a single exact role participate and reserved aliases survive editing conflicts", () => {
  assert.ok(isEnvironment(trip));
  assert.deepEqual(userAliases(scent), ["Сверка"]);
  assert.ok(isAnalysis(decoys[2]));
  assert.deepEqual(userAliases(decoys[2]), ["Check"]);
  assert.deepEqual(userAliases(decoys[1]), ["environment/v1", "analysis/v1"]);
  assert.ok(!isAnalysis(decoys[1]));
  for (const item of [...decoys, {type:"note", aliases:"environment/v1"}, null]) assert.equal(isEnvironment(item), false);
  assert.equal(newEnvironmentURL("a & b", "p+1"), "#new/environment?direction=a+%26+b&project=p%2B1");
  assert.equal(parentView(newEnvironmentURL("it", shop.id)), environmentsURL("it"));
  assert.equal(parentView("#new/analysis?environment=n%2F1"), "#record/n%2F1");
  assert.equal(environmentsURL(), "#environments");
  assert.equal(parentView("#environments"), "#overview");
  assert.equal(parentView("#environments?id=a%2Bb"), "#environments");
  assert.equal(parentView("#record/shop", "environments"), "#environments");
  assert.equal(parentView("#record/shop?view=full", "environments"), "#record/shop");
  assert.equal(environmentsURL("i & t", {q:"a+b", page:2, id:"n/1"}), "#environments?direction=i+%26+t&q=a%2Bb&page=2&id=n%2F1");
  assert.equal(parentView(environmentsURL("it") + "&id=shop"), environmentsURL("it"));
  assert.equal(parentView("#records?view=compare"), "#records");
});

test("environment catalog keeps name, direction and stable ID in sync without reading hidden cards", async () => {
  const {doc, getHash, cleanup} = installDOM();
  try {
    const opened = [];
    const {main, show} = fixture(doc, [shop, trip, scent, ...decoys], (host, id) => {
      opened.push(id);
      host.textContent = "Question for " + id;
    });
    await show("#records");
    assert.equal(main.querySelectorAll(".record-row").length, 10);
    assert.ok(main.querySelector('a[href="#records?view=compare"]'));
    assert.equal(main.querySelector('a[href="#environments"]'), null);
    await show(environmentsURL());
    assert.equal(main.querySelector(".environment-nav [aria-current]").href, "#environments");
    assert.ok(main.querySelector('.environment-nav a[href="#gateway"]'));
    assert.equal(main.querySelectorAll(".environment-row").length, 3);
    assert.equal(main.querySelector(".environment-row").href, "#environments?id=shop");
    const search = main.querySelector("input");
    search.value = "сверка";
    search.dispatch("input");
    assert.deepEqual(main.querySelectorAll(".catalog-scope").map(row => row.textContent), ["Личное", "Парфюмерия"]);
    assert.deepEqual(opened, []);
    const filter = getHash();
    const [first, second] = main.querySelectorAll(".environment-row");
    assert.equal(first.href, filter + "&id=trip");
    await show(second.href);
    assert.deepEqual(opened, ["scent"]);
    assert.equal(main.querySelector(".environment-switch").href, filter);
    assert.equal(main.querySelector(".environment-row[aria-current]").dataset.recordId, "scent");
    const area = main.querySelector("select");
    area.value = "personal";
    area.dispatch("change");
    assert.doesNotMatch(getHash(), /&id=/);
    assert.doesNotMatch(main.textAll(), /Question for/);
    assert.equal(main.querySelector(".button-primary").href, newEnvironmentURL("personal"));
    assert.deepEqual(opened, ["scent"]);
    await show(environmentsURL("it") + "&id=plain");
    assert.deepEqual(opened, ["scent"]);
    assert.equal(main.querySelectorAll(".environment-row").length, 1);
    await show("#records?view=compare");
    assert.ok(main.querySelector(".env-compare"));
  } finally { cleanup(); }
});

test("empty, ambiguous, paged and changing catalogs never reuse another environment's detail panel", async () => {
  const {doc, getHash, cleanup} = installDOM();
  try {
    const empty = fixture(doc, decoys);
    await empty.show(environmentsURL());
    assert.match(empty.main.textAll(), /Окружений пока нет/);
    assert.equal(empty.main.querySelector(".environment-picker"), null);
    assert.ok(empty.main.querySelector('.environment-nav a[href="#gateway"]'));
    assert.equal(empty.main.querySelector(".button-primary").href, "#new/environment");
    assert.ok(empty.main.querySelector('a[href="#records?view=compare"]'));
    const repeated = Array.from({length: 42}, (_, n) => note("id" + n, "Совпадение", "personal"));
    let finish;
    const {main, show} = fixture(doc, repeated, (host, id) => new Promise(resolve => {
      finish = () => { host.textContent = "late " + id; resolve(); };
    }));
    const loading = show(environmentsURL("", {id:"id21"}));
    assert.match(getHash(), /page=2&id=id21/);
    assert.equal(main.querySelector(".environment-row .record-path").textContent, "Notes/id20.md");
    const search = main.querySelector("input");
    search.value = "неизвестно";
    search.dispatch("input");
    finish();
    await loading;
    assert.doesNotMatch(getHash(), /page=|id=/);
    assert.doesNotMatch(main.textAll(), /late/);
    assert.match(main.textAll(), /Совпадений нет/);
    main.querySelector(".environment-picker button").click();
    assert.equal(getHash(), environmentsURL());
    assert.equal(doc.activeElement, search);
    main.querySelector(".pager button").click();
    assert.match(getHash(), /page=2/);
  } finally { cleanup(); }
});

test("palette separates names from citations, requires ambiguous choices, and clears stale options", async () => {
  const {doc, cleanup} = installDOM({trackTimers:true});
  try {
    const opened = [];
    const go = href => opened.push(href);
    quickCommands({go}).find(cmd => cmd.id === "nav-environments").run();
    assert.equal(opened.pop(), environmentsURL());
    const revision = "f".repeat(64);
    const response = {cards:[trip, scent], items:[]};
    const palette = mountCommandPalette(doc.body, {...makeUI(doc), go, api: async path => {
      assert.match(path, /cards=1/);
      return response;
    }});
    const {dialog} = palette;
    const key = value => dialog.dispatch("keydown", {key:value});
    palette.open();
    await palette.runQuery("Сверка");
    assert.match(dialog.textAll(), /Парфюмерия/);
    assert.match(dialog.textAll(), /Личное/);
    assert.equal(dialog.querySelector(".is-active"), null);
    assert.equal(dialog.querySelector("input").hasAttribute("aria-activedescendant"), false);
    key("Enter");
    assert.deepEqual(opened, []);
    key("ArrowUp");
    assert.equal(dialog.querySelector("input").getAttribute("aria-activedescendant"), "palette-result-1");
    key("Enter");
    assert.equal(opened.pop(), "#record/scent");
    response.cards = [shop];
    response.items = [{...shop, start:27, text:"Правило", revision}];
    palette.open();
    await palette.runQuery("Окружения");
    key("Enter");
    assert.equal(opened.pop(), environmentsURL());
    palette.open();
    await palette.runQuery("Учебный магазин");
    const titles = dialog.querySelectorAll(".palette-option-title").map(el => el.textContent);
    assert.deepEqual(titles, ["Учебный магазин", "К строке 27 · Учебный магазин"]);
    key("Enter");
    assert.equal(opened.pop(), "#record/shop");
    palette.open();
    await palette.runQuery("Учебный магазин");
    key("ArrowDown");
    key("Enter");
    assert.equal(opened.pop(), "#record/shop?line=27&revision=" + revision + "&via=search");
    palette.open();
    const input = dialog.querySelector("input");
    input.value = "другой запрос";
    input.dispatch("input");
    key("Enter");
    assert.deepEqual(opened, []);
    key("Escape");
    assert.equal(dialog.open, false);
  } finally { cleanup(); }
});

test("palette, Markdown and Gantt address nested originals safely and keep SHA routes", () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);
    const sha = "af".repeat(32);
    for (const path of ["Sources/Originals/Import/Заказ №1 + 2.md", "Sources/Extracted/TestUX.txt"]) {
      const expected = "/original/?" + new URLSearchParams({path, start:2});
      assert.equal(originalURL(path, 2), expected);
      assert.deepEqual(searchResultRoute({type:"original", path, start:2}), {href:expected, external:true, kindLabel:"Оригинал"});
      const anchor = evidenceLink(ui, "", {path, id:sha, line:2, href:"https://other.invalid/"});
      assert.equal(anchor.href, expected);
      assert.equal(anchor.target, "_blank");
      assert.equal(anchor.rel, "noopener");
      const doc = recordDocument(shop, "[Источник, строка 2](<../" + path + ">)", ui);
      assert.equal(doc.querySelector("a").href, expected);
    }
    const original = "Sources/Originals/" + sha + ".md";
    assert.equal(originalURL(original, 27, sha), "/original/" + sha + "?start=27");
    assert.equal(originalURL(original, 2, "c".repeat(64)), null);
    assert.equal(evidenceLink(ui, "", {path:original, id:sha, line:2, available:false}), null);
    for (const path of ["Sources/Originals/../x.md", "Sources/Extracted/.hidden/a.md", "Sources/Attachments/doc.pdf", "Other/card.md"]) {
      assert.equal(originalURL(path, 2), null);
      assert.equal(searchResultRoute({type:"original", path, start:2}).href, "#overview");
    }
  } finally { cleanup(); }
});

test("numbered Markdown citations preserve versions across card paths and refuse stale line highlights", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const revision = "a".repeat(64);
    const ui = makeUI(doc);
    const markdown = [
      "[Письмо](Письмо.md#L9@" + revision + ")",
      "[Проект](../Projects/Маяк.md#L4)",
      "[Источник, строка 5](../Directions/Дом.md)",
      "[Source, line 7](Письмо.md)",
      "[Оригинал](../Sources/Extracted/Evidence.txt#L2)",
      "[Текущая](#L3@" + revision + ")",
      "[Раздел](Письмо.md#Текст)",
      "[Неполная ревизия](Письмо.md#L9@abcd)"
    ].join("\n\n");
    const rendered = recordDocument(shop, markdown, ui);
    const targets = rendered.querySelectorAll("a").map(a => new URL(a.href, location.href));
    const query = targets.map(url => new URLSearchParams(url.hash.split("?")[1]));
    assert.equal(query[0].get("path"), "Notes/Письмо.md");
    assert.equal(query[0].get("revision"), revision);
    assert.deepEqual(query.slice(0, 4).map(params => params.get("line")), ["9", "4", "5", "7"]);
    assert.equal(query[1].get("path"), "Projects/Маяк.md");
    assert.equal(query[2].get("path"), "Directions/Дом.md");
    assert.equal(targets[4].pathname, "/original/");
    assert.equal(targets[4].searchParams.get("start"), "2");
    assert.match(targets[5].hash, /^#record\/shop\?line=3&revision=/);
    assert.equal(query[6].get("section"), "Текст");
    assert.equal(query[7].has("line"), false);
    const main = doc.createElement("main");
    doc.body.append(main);
    const current = {id:"letter", title:"Письмо", type:"note", path:"Notes/Письмо.md", revision,
      raw:"\n".repeat(8) + "Рейс R7", body:"Рейс R7"};
    const ctx = {getPageVersion:() => 3, api: async path => {
      assert.equal(new URLSearchParams(path.split("?")[1]).get("path"), current.path);
      return current;
    }};
    await recordPage(main, ctx, "", query[0], 3);
    assert.equal(main.querySelector(".source-line.highlight .line-text").textContent, "Рейс R7");
    current.revision = "b".repeat(64);
    current.raw = "\n".repeat(8) + "Рейс R8";
    await recordPage(main, ctx, "", query[0], 3);
    assert.equal(main.querySelector(".source-line.highlight"), null);
    assert.match(main.querySelector(".field-error").textContent, /не совпадает/);
    assert.ok(main.querySelector('a[href="#record/letter"]'));
  } finally { cleanup(); }
});
