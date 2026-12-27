import assert from "node:assert/strict";
import test from "node:test";

import {createMemoryStorage, installDOM} from "./helpers/dom-fake.mjs";
import {overviewPage} from "../second_brain/web/app/overview-page.js";
import {recordsPage} from "../second_brain/web/app/records-page.js";
import {populateAreas} from "../second_brain/web/app/sidebar.js";
import {overviewComposer, projectShortcuts} from "../second_brain/web/overview/overview-tools.js";

function workspace(t) {
  const storage = createMemoryStorage();
  const {doc, cleanup} = installDOM({storage});
  t.after(cleanup);
  const main = doc.createElement("main");
  doc.body.append(main);
  return {main, storage};
}

test("a fresh vault offers real starting actions without suppressing incoming materials or checks", async t => {
  const {main} = workspace(t);
  const reads = [];
  const api = async path => {
    reads.push(path);
    if (path === "overview/attention") return {inboxNew: 7, upcoming: []};
    return {items: [], total: 0, offset: 0};
  };
  const data = {records: [], peopleCount: 0, name: "Песочница", root: "/new", folders: []};
  await overviewPage(main, {data, api, directions: [], render() {}});
  assert.deepEqual([...main.querySelectorAll(".first-steps a")].map(a => a.href),
    ["#new/direction", "#new/project", "#new/note"]);
  assert.equal(main.querySelector(".work-stats"), null);
  assert.equal(main.querySelector(".attention-signal-value").textContent, "7");
  assert.ok(main.querySelector(".quick-form"));
  assert.ok(reads.some(path => path.startsWith("inbox/arrivals")));
  main.replaceChildren();
  await overviewPage(main, {data: {...data, warnings: ["Ошибка чтения"]}, api, directions: [], render() {}});
  assert.equal(main.querySelector(".first-steps"), null);
  assert.equal(main.querySelector(".field-error").textContent, "Ошибка чтения");
});

test("in-memory text follows the same vault only and is never written to Web Storage", t => {
  const {main, storage} = workspace(t);
  const mount = (root, binding = "v1") => {
    main.replaceChildren(overviewComposer(main, root, assert.fail, assert.fail, binding));
    return main.querySelector("textarea");
  };
  const text = mount("/a");
  text.value = "Черновик";
  text.dispatch("input");
  assert.equal(mount("/a").value, text.value);
  assert.equal(mount("/a", "v2").value, "");
  assert.equal(mount("/b").value, "");
  assert.equal(storage.map.size, 0);
});

test("a quick capture binds the write, ignores repeat submission and refreshes the current overview", async t => {
  const {main} = workspace(t);
  const writes = [];
  let release;
  const response = new Promise(resolve => { release = resolve; });
  const api = async (path, data, binding) => {
    if (path === "planning-vault") return {root: "/a", binding: "a1"};
    writes.push({path, data, binding});
    return response;
  };
  let refreshes = 0;
  main.append(overviewComposer(main, "/a", api, assert.fail));
  const form = main.querySelector("form");
  form.querySelector("textarea").value = "  Сохранить #1\n";
  const request = form.trigger("submit");
  await form.trigger("submit");
  main.replaceChildren(overviewComposer(main, "/a", api, () => refreshes++));
  assert.equal(main.querySelector("button").disabled, true);
  assert.equal(main.querySelector("textarea").readOnly, true);
  release({path: "Inbox/New/A #1.md"});
  await request;
  assert.deepEqual(writes, [{path: "inbox/text", data: {text: "  Сохранить #1\n"}, binding: "a1"}]);
  assert.equal(refreshes, 1);
  assert.equal(main.querySelector("textarea").value, "");
  assert.equal(main.querySelector(".quick-feedback a").href, "#inbox?path=Inbox%2FNew%2FA+%231.md");
});

test("validation and a different server leave the draft intact, processed receipts open the original", async t => {
  const {main} = workspace(t);
  let current = "/b", binding = "a1";
  const calls = [];
  const api = async path => {
    calls.push(path);
    if (path === "planning-vault") return {root: current, binding};
    return {path: "Inbox/Processed/a.md", alreadyProcessed: true, revision: "x/y"};
  };
  main.append(overviewComposer(main, "/a", api, () => {}, "a1"));
  const input = main.querySelector("textarea");
  const submit = () => main.querySelector("form").trigger("submit");
  input.value = "   ";
  await submit();
  assert.equal(calls.length, 0);
  input.value = "Идея";
  await submit();
  assert.deepEqual(calls, ["planning-vault"]);
  assert.match(main.querySelector(".quick-feedback").textContent, /Хранилище изменилось/);
  assert.equal(input.value, "Идея");
  assert.equal(input.readOnly, false);
  current = "/a";
  binding = "b1";
  await submit();
  assert.deepEqual(calls, ["planning-vault", "planning-vault"]);
  assert.equal(input.value, "Идея");
  binding = "a1";
  await submit();
  assert.equal(main.querySelector(".quick-feedback a").href, "/original/x%2Fy");
  assert.equal(input.value, "");
});

test("direction shortcuts retain stable IDs, escape titles and expose the rest of the catalog", t => {
  const {main} = workspace(t);
  const items = Array.from({length: 8}, (_, i) => ({id: "a/" + i, title: "<i>Дом</i> " + i}));
  populateAreas(main, items);
  assert.equal(main.querySelectorAll(".area-shortcut").length, 6);
  assert.equal(main.querySelector(".area-shortcut").href, "#record/a%2F0");
  assert.equal(main.querySelector(".area-shortcut").textContent, items[0].title);
  assert.equal(main.querySelector("i"), null);
  assert.equal(main.querySelector(".area-more").href, "#records?type=direction");
  populateAreas(main, []);
  assert.equal(main.querySelector(".area-more").href, "#new/direction");
});

test("overview orders ongoing projects first, keeps unknown status visible, and excludes closed and cancelled work", t => {
  const {main} = workspace(t);
  const records = [
    {status: "завершён", statusGroup: "done"},
    {status: "на паузе", statusGroup: "on_hold"},
    {status: "planned", statusGroup: "planned"},
    {status: "отменён", statusGroup: "cancelled"},
    {status: ""},
    {status: "Закрыт только первый этап"},
  ].map((fields, i) => ({type: "project", title: "Проект " + i, id: "p" + i, direction: "d", ...fields}));
  main.append(projectShortcuts({records}, [{id: "d", title: "Дом"}]));
  const rows = main.querySelectorAll(".project-shortcut");
  assert.deepEqual([...rows].map(a => a.href), ["#record/p4", "#record/p2", "#record/p1", "#record/p5"]);
  assert.equal(rows[0].querySelector("small").textContent, "Дом");
  assert.equal(rows[3].querySelector("small").textContent, "Дом · Закрыт только первый этап");
});

test("catalog keeps its view and paths on Back, shows duplicate paths and resets a scoped filter", t => {
  const {main} = workspace(t);
  const records = [
    {type: "direction", id: "d", title: "Дом", path: "Directions/Home.md"},
    {type: "note", id: "a", title: "Смета", path: "Notes/A.md", direction: "d"},
    {type: "note", id: "b", title: "смета", path: "Notes/B.md"}
  ];
  const ctx = {data: {records, name: "Дом"}, directions: [records[0]], byId: new Map(records.map(row => [row.id, row]))};
  recordsPage(main, ctx, new URLSearchParams("direction=d&type=note"));
  assert.equal(main.querySelector(".record-path.disambiguate").textContent, "Notes/A.md");
  assert.equal(main.querySelector("a.button-primary").href, "#new/note?direction=d");
  main.querySelector(".catalog-display .text-link").click();
  assert.equal(main.querySelectorAll(".record-row").length, 3);
  assert.equal(main.querySelectorAll(".disambiguate").length, 2);
  main.querySelector(".catalog-views").lastElementChild.click();
  main.querySelector(".catalog-paths").click();
  main.replaceChildren();
  recordsPage(main, ctx, new URLSearchParams());
  assert.equal(main.querySelector(".catalog").dataset.layout, "grid");
  assert.ok(main.querySelector(".catalog.show-paths"));
  assert.equal(main.querySelector(".catalog-paths").getAttribute("aria-pressed"), "true");
});
