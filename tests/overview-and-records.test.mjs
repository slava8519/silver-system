import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {overviewPage} from "../second_brain/web/app/overview-page.js";
import {newLink, newRecordURL, recordsPage} from "../second_brain/web/app/records-page.js";
import {recordPage} from "../second_brain/web/app/record-page.js";
import {editPage} from "../second_brain/web/app/record-editor.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("newRecordURL, newLink, overviewPage, and recordsPage cover filters, lazy direction states, and warnings", async () => {
  const {doc, hist, replaced, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#overview"});
  try {
    assert.equal(newRecordURL(), "#new/note");
    assert.equal(newRecordURL("project", "dir1"), "#new/project?direction=dir1");
    const linkEl = newLink("note", "dir1");
    assert.equal(linkEl.href, "#new/note?direction=dir1");

    const data = {
      name: "Мой мозг",
      root: "/tmp/vault",
      peopleCount: 4,
      folders: [{path: "Inbox", files: 3, count: 2}],
      warnings: ["Предупреждение 1"],
      warningTotal: 3,
      records: [
        {id: "d1", type: "direction", title: "ИТ-проекты", path: "Directions/IT.md", aliases: ["Ёлка"]},
        {id: "p1", type: "project", title: "Маяк", path: "Projects/Beacon.md", direction: "d1", aliases: ["Beacon"]},
        {id: "n1", type: "note", title: "Заметка без направления", path: "Notes/Loose.md", direction: null},
      ],
    };
    const directions = [data.records[0]];
    const byId = new Map(data.records.map(r => [r.id, r]));

    const apiCalls = [];
    const api = async endpoint => {
      apiCalls.push(endpoint);
      if (endpoint.startsWith("inbox/arrivals")) return {items: [], total: 0, offset: 0};
      if (endpoint === "overview/attention") return {urgent: [], upcoming: [], primaryPlanId: null};
      if (endpoint.startsWith("direction-states")) return {items: [], total: 0, offset: 0};
      return {};
    };

    const main = doc.createElement("main");
    doc.body.append(main);
    let renderCount = 0;
    await overviewPage(main, {data, directions, api, render: () => { renderCount += 1; }});

    assert.equal(main.querySelector(".field-error").textContent, "Предупреждение 1");
    assert.ok(main.querySelector('a[href="#check"]'));
    assert.equal(main.querySelectorAll(".work-stat").length, 4);
    assert.equal(main.querySelector('a[href="#people"] .metric-count').textContent, "4");

    // Lazy direction-states toggle loads once on open
    const states = main.querySelector(".overview-states");
    assert.equal(apiCalls.some(c => c.startsWith("direction-states")), false);
    states.open = true;
    await states.trigger("toggle");
    assert.equal(apiCalls.filter(c => c.startsWith("direction-states")).length, 1);
    await states.trigger("toggle");
    assert.equal(apiCalls.filter(c => c.startsWith("direction-states")).length, 1);

    // recordsPage filtering (ё/е normalization, "none" direction, empty filter vs empty vault)
    main.replaceChildren();
    recordsPage(main, {data, byId, directions}, new URLSearchParams("q=%D0%B5%D0%BB%D0%BA%D0%B0"));
    assert.equal(main.querySelectorAll(".record-row").length, 1);
    assert.ok(main.querySelector(".record-row .row-title").textContent.includes("ИТ-проекты"));

    const [search] = main.querySelectorAll("input");
    const [typeSelect, dirSelect] = main.querySelectorAll("select");
    search.value = "";
    dirSelect.value = "none";
    dirSelect.dispatch("change");
    assert.equal(main.querySelectorAll(".record-row").length, 1);
    assert.ok(main.querySelector(".record-row .row-title").textContent.includes("Заметка без направления"));
    assert.equal(main.querySelector("header a.button-primary").href, "#new/note");

    typeSelect.value = "project";
    dirSelect.value = "d1";
    typeSelect.dispatch("change");
    assert.equal(main.querySelector("header a.button-primary").href, "#new/project?direction=d1");
    assert.ok(replaced.some(h => h.includes("type=project")));
    assert.ok(hist.state === null);

    search.value = "нет такого";
    search.dispatch("input");
    assert.ok(main.querySelector(".empty-state").textContent.includes("По этому фильтру карточек не найдено."));
    assert.equal(renderCount, 0);

    main.replaceChildren();
    recordsPage(main, {data: {...data, records: []}, byId: new Map(), directions: []}, new URLSearchParams());
    assert.ok(main.querySelector(".empty-state").textContent.includes("В хранилище пока нет карточек."));
  } finally {
    cleanup();
  }
});

test("recordPage handles redirects, outdated revision, lazy sourceLines, relations, and editor launch", async () => {
  const {doc, getHash, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#record/n1"});
  let session = null;
  try {
    const main = doc.createElement("main");
    doc.body.append(main);
    let version = 1;
    let redirects = 0;

    // Redirect for person/plan/report_issue
    await recordPage(main, {
      api: async () => ({id: "p1", type: "person", title: "Анна"}),
      go: () => {},
      render: async () => { redirects += 1; },
      refreshAfterEdit: async () => {},
      getPageVersion: () => version,
    }, "p1", new URLSearchParams(), version);
    assert.equal(redirects, 1);
    assert.equal(getHash(), "#person/p1");

    // Full note view with outdated revision, missing field, sourceLines, direction missing, and openEditor
    const noteRecord = {
      id: "n1",
      type: "note",
      title: "Архитектура",
      path: "Notes/Arch.md",
      root: "/tmp/vault",
      vaultName: "V",
      direction: "d-missing",
      aliases: ["Arch"],
      revision: "rev-2",
      raw: "# Архитектура\n\n## Детали\nТекст\n",
      body: "## Детали\nТекст\n",
      fieldSources: {},
    };
    const api = async rel => {
      if (rel.startsWith("record?")) return noteRecord;
      if (rel === "workspace/context?directions=1") return {name: "V", directions: [{id: "d1", title: "ИТ"}]};
      return {};
    };
    await recordPage(main, {
      api,
      go: () => {},
      render: async () => {},
      refreshAfterEdit: async () => {},
      getPageVersion: () => version,
    }, "n1", new URLSearchParams("revision=rev-1&field=due&line=2"), version);

    assert.ok(main.querySelector(".obsidian-open-link").href.startsWith("obsidian://open?"));
    assert.ok(main.querySelector(".field-error").textContent.includes("Карточка изменилась"));
    assert.ok(main.textAll().includes("Поле сейчас не задано."));
    assert.ok(main.textAll().includes("Направление не найдено"));

    const sourceBox = main.querySelector(".record-source");
    assert.equal(sourceBox.open, false);
    sourceBox.open = true;
    sourceBox.dispatch("toggle");
    assert.equal(main.querySelector(".report-prose").hidden, true);
    assert.ok(sourceBox.querySelectorAll(".source-line").length >= 3);

    // Direction record with map focus failure fallback
    main.replaceChildren();
    await recordPage(main, {
      api: async rel => {
        if (rel.startsWith("record?")) {
          return {
            id: "d1", type: "direction", title: "ИТ", path: "Directions/IT.md", vaultName: "V",
            revision: "r1", raw: "# ИТ", body: "", nextStep: "Шаг",
            projectUpdates: {briefs: [], events: [], warnings: [], total: 0, archivedQuarters: []},
          };
        }
        if (rel.startsWith("map?")) throw new Error("map down");
        return {};
      },
      go: () => {},
      render: async () => {},
      refreshAfterEdit: async () => {},
      getPageVersion: () => version,
    }, "d1", new URLSearchParams(), version);
    assert.ok(main.querySelector('a[href="#map?id=d1"]'));
    assert.ok(main.querySelector(".record-facts").textAll().includes("Шаг"));
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    session?.close();
    cleanup();
  }
});

test("editPage handles create mode requestId reuse/rotation and edit mode field-diffing", async () => {
  const {doc, cleanup} = installDOM({initialHref: "http://127.0.0.1:8765/#new/note"});
  try {
    const main = doc.createElement("main");
    doc.body.append(main);
    const apiCalls = [];
    let failFirstCreate = true;
    const api = async (rel, payload) => {
      apiCalls.push({rel, payload});
      if (rel === "workspace/context?directions=1") {
        return {name: "V", directions: [{id: "d1", title: "ИТ"}]};
      }
      if (rel === "records/create") {
        if (failFirstCreate) {
          failFirstCreate = false;
          throw new Error("Transient error");
        }
        return {id: "created-1"};
      }
      if (rel.startsWith("record?")) {
        return {
          id: "p1", type: "project", title: "Проект", direction: "d1",
          aliases: ["A"], status: "active", projectStart: "2026-01-01",
          due: "2026-12-31", nextStep: "Step", body: "Text", revision: "rev-1",
        };
      }
      if (rel === "records/edit") return {id: "p1", revision: "rev-2"};
      return {};
    };

    const navigated = [];
    await editPage(main, {
      api,
      go: h => navigated.push(h),
      refreshAfterEdit: async () => {},
      getPageVersion: () => 1,
    }, null, "unknown-kind", new URLSearchParams("direction=d-missing"), 1);

    const form = main.querySelector("form");
    const typeSelect = form.querySelectorAll("select")[0];
    assert.equal(typeSelect.value, "note"); // fallback from unknown kind

    // Switch to project so meta becomes visible, then direction hides area
    typeSelect.value = "direction";
    typeSelect.dispatch("change");
    assert.equal(form.querySelector('select[name="direction"]').parentElement.hidden, true);
    typeSelect.value = "note";
    typeSelect.dispatch("change");

    form.querySelector('input[name="title"]').value = "Новая заметка";
    form.querySelector('textarea[name="body"]').value = "Содержимое";
    await form.trigger("submit");
    await form.trigger("submit"); // retry identical payload -> same requestId
    const creates = apiCalls.filter(c => c.rel === "records/create");
    assert.equal(creates.length, 2);
    assert.equal(creates[0].payload.requestId, creates[1].payload.requestId);
    assert.deepEqual(navigated, ["#record/created-1"]);

    // Close page guard before opening modal edit
    leaveEditor(() => {});

    // Edit mode: opens modal dialog and sends only diffed fields + revision
    const trigger = makeUI(doc).button("Edit");
    doc.body.append(trigger);
    let refreshed = null;
    await editPage(main, {
      api,
      go: () => {},
      refreshAfterEdit: async saved => { refreshed = saved; },
      getPageVersion: () => 1,
    }, "p1", null, new URLSearchParams(), 1, trigger);

    const dialogForm = doc.body.querySelector(".editor-dialog form");
    const details = dialogForm.querySelector(".editor-properties");
    assert.equal(details.open, false);
    dialogForm.querySelector('input[name="title"]').dispatch("invalid");
    assert.equal(details.open, true);

    dialogForm.querySelector('input[name="title"]').value = "Проект обновлен";
    await dialogForm.trigger("submit");
    const editCall = apiCalls.find(c => c.rel === "records/edit");
    assert.equal(editCall.payload.id, "p1");
    assert.equal(editCall.payload.revision, "rev-1");
    assert.equal(editCall.payload.title, "Проект обновлен");
    assert.equal("body" in editCall.payload, false);
    assert.equal(refreshed.revision, "rev-2");
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("catalog pagination restores an exact filtered page, clamps stale URLs, and resets on input", () => {
  const {doc, getHash, cleanup} = installDOM({initialHref:"http://127.0.0.1:8765/#records?type=note&q=test&page=2"});
  try {
    const records = Array.from({length:221},(_,i) => ({id:"n"+i, type:"note", title:"Test " + i, path:"Notes/" + i + ".md"}));
    const data = {records, name:"Vault"};
    const main = doc.createElement("main");
    doc.body.append(main);
    const render = params => {
      main.replaceChildren();
      recordsPage(main, {data, directions:[], byId:new Map()}, new URLSearchParams(params));
    };
    render("type=note&q=test&page=2");
    const shown = () => main.querySelectorAll(".record-row").length;
    assert.equal(shown(), 100);
    assert.equal(main.querySelector(".record-row").href, "#record/n100");
    main.querySelectorAll(".pager button").at(-1).click();
    assert.equal(shown(), 21);
    assert.match(getHash(), /type=note&q=test&page=3/);
    render("type=note&q=test&page=999");
    assert.equal(shown(), 21);
    assert.match(getHash(), /page=3/);
    const input = main.querySelector("input");
    input.value = "Test 22";
    input.dispatch("input");
    assert.equal(shown(), 2);
    assert.doesNotMatch(getHash(), /page=/);
    assert.equal(main.querySelector(".pager"), null);
  } finally {cleanup();}
});
