import test from "node:test";
import assert from "node:assert/strict";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {renderEnvironmentCatalog} from "../second_brain/web/environments/catalog.js";
import {renderComparison} from "../second_brain/web/environments/compare.js";
import {gatewayPage} from "../second_brain/web/gateway/dashboard.js";
import {journal} from "../second_brain/web/gateway/status.js";
import {personalizationPage} from "../second_brain/web/personalization/panel.js";
import {reportPrompt, reportRequestText} from "../second_brain/web/reports/report-prompt.js";
import {editionBadge} from "../second_brain/web/reports/reports-catalog.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";

test("the report preview displays the exact prompt before copying, including the selected revision and evidence", async () => {
  const copied = [];
  const {doc, cleanup} = installDOM({trackTimers:true, clipboard: {writeText: async value => copied.push(value)}});
  try {
    const vault = {root: "/Research"};
    const content = {template:{id:"t1", title:"Дайджест", version:3}, body:"<draft>",
      sources:[{path:"Notes/Proof.md", line:8, quote:"Итог", claim:"Сверка"}]};
    const panel = reportPrompt(makeUI(doc), vault, () => content);
    doc.body.append(panel);
    panel.querySelector("input").value = "Маяк";
    const preview = panel.querySelector('[aria-haspopup="dialog"]');
    preview.click();
    const text = reportRequestText(vault, content, "Маяк");
    assert.equal(doc.querySelector("dialog textarea").value, text);
    assert.ok(doc.querySelector("dialog textarea").readOnly);
    assert.deepEqual(copied, []);
    content.body = "Changed after opening";
    await doc.querySelector("dialog .button-primary").trigger("click");
    assert.deepEqual(copied, [text]);
    doc.querySelector("dialog .button-secondary").click();
    assert.equal(doc.activeElement, preview);
  } finally {
    if (editorDialogOpen()) leaveEditor(() => {});
    cleanup();
  }
});

test("a locally changed or unverified edition has a distinct warning instead of the completed status", () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);
    assert.equal(editionBadge(ui, {editorialStatus:"final"}).dataset.status, "final");
    for (const flags of [{approvalState:"legacy"}, {publicationState:"changed"}, {publicationState:"unknown"}]) {
      const badge = editionBadge(ui, {editorialStatus:"posted", ...flags});
      assert.equal(badge.dataset.status, "review");
      assert.match(badge.textContent, /не сверена|локальная правка/);
    }
  } finally { cleanup(); }
});

test("the gallery shows only user aliases and does not read the environment until it is selected", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const main = doc.createElement("main");
    const records = ["ИТ", "Личное", "Парфюмерия"].map((title, index) => ({
      type:"note", title, id:String(index), aliases:["environment/v1", "Alias " + index]
    }));
    const context = {data:{name:"Training", records}, directions:[], byId:new Map(), openRecord:assert.fail};
    const filters = {
      catalogFilters:() => ({area:doc.createElement("select"), keyword:doc.createElement("input")}),
      filterMatches:() => true, scopeName:() => "", showCatalogWarnings:() => {}
    };
    await renderEnvironmentCatalog(main, context, new URLSearchParams(), filters);
    assert.deepEqual(main.querySelectorAll(".environment-aliases").map(row => row.textContent), ["Alias 0", "Alias 1", "Alias 2"]);
    assert.doesNotMatch(main.textContent, /environment\/v1/);
  } finally { cleanup(); }
});

test("comparison restores eligible IDs after reading a note and clears a restored selection", () => {
  const {doc, hist, cleanup} = installDOM({initialHref:"http://localhost/#records?view=compare"});
  try {
    const main = doc.createElement("main");
    doc.body.append(main);
    const records = ["ИТ", "Личное", "Парфюмерия"].map((title, index) => ({
      type:"note", title, id:String(index), path:"Notes/" + title + ".md"
    }));
    const show = () => {
      main.replaceChildren();
      const byId = new Map(records.map(row => [row.id, row]));
      renderComparison(main, {data:{records}, byId}, new URLSearchParams());
    };
    show();
    for (const box of main.querySelectorAll(".env-choice input")) {
      box.checked = true;
      box.dispatch("change");
    }
    assert.equal(main.querySelector(".button-primary").disabled, false);
    assert.deepEqual(hist.state.compareNotes.ids, ["0", "1", "2"]);
    assert.doesNotMatch(JSON.stringify(hist.state), /Notes\//);
    records[0].aliases = ["environment/v1"];
    records.pop();
    show();
    assert.ok(main.querySelector(".button-primary").disabled);
    assert.equal(main.querySelector(".env-selection-list button").textContent, "Личное");
    main.querySelector(".env-selection .text-link").click();
    assert.deepEqual(hist.state.compareNotes.ids, []);
    assert.equal(main.querySelector(".env-choice input").checked, false);
    assert.equal(doc.activeElement, main.querySelector(".environment-search input"));
  } finally { cleanup(); }
});

test("old mixed profiles show external sources first and keep local receipts separately", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const view = doc.createElement("main");
    const state = {
      configured:true, profile:"demo", events:[],
      local:{paused:false, pending:[], unknown:[], unresolved:0, events:[], sessions:{}, operations:[], modes:["daily"], tools:[]},
      sources:[{id:"logs", group:"g", allowed:0, denied:1, errors:0, active:0, tools:[]}],
      groups:[{id:"g", active:0, calls:1, units:1, concurrency:1, perMinute:8, unitsPerMinute:40}]
    };
    const api = async (path, body) => {
      assert.equal(body, undefined);
      if (path === "planning-vault") return {name:"Test",binding:"vault"};
      assert.equal(path, "gateway");
      return state;
    };
    await gatewayPage(view, new URLSearchParams(), api);
    assert.equal(view.querySelector(".gateway-local"), null);
    assert.equal(view.querySelector(".gateway-row[aria-current]").href, "#gateway?source=logs");
    await gatewayPage(view, new URLSearchParams("history=1"), api);
    assert.ok(view.querySelector(".gateway-local"));
    assert.equal(view.querySelector('[data-action="toggle-local"]'), null);
    assert.equal(view.querySelector('[data-action="toggle-access"]'), null);
    state.local.unresolved = 1;
    await gatewayPage(view, new URLSearchParams("source=logs"), api);
    assert.ok(view.querySelector('[data-action="toggle-access"]'));
    assert.equal(view.querySelector(".gateway-row[aria-current]").href, "#gateway?source=logs");
    assert.equal(view.querySelector(".gateway-local-alerts a").href, "#gateway?history=1");
    await gatewayPage(view, new URLSearchParams("source=missing"), api);
    const placeholder = view.querySelector(".gateway-picker select option");
    assert.ok(placeholder.disabled && placeholder.selected);
    assert.equal(view.querySelector('[data-action="toggle-access"]'), null);
  } finally { cleanup(); }
});

test("log filters work locally and do not expose unrecognized diagnostic fields", () => {
  const {cleanup} = installDOM();
  try {
    const log = journal(["ok", "denied", "untrusted-state"].map(outcome => ({
      tool:"read", durationMs:10, time:"2026-03-04T20:01:02Z", outcome, reason:"untrusted-diagnostic"
    })));
    assert.doesNotMatch(log.textContent, /untrusted/);
    const control = log.querySelector("select");
    const filter = value => {
      control.value = value;
      control.dispatch("change");
      return log.querySelectorAll("li").filter(row => !row.hidden).map(row => row.dataset.outcome);
    };
    assert.deepEqual(filter("denied"), ["denied"]);
    assert.deepEqual(filter(""), ["ok", "denied", "error"]);
  } finally { cleanup(); }
});

test("glossary filters can be reset without writing settings or leaving the active tab", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const main = doc.createElement("main");
    const items = [{
      id: "11111111-1111-4111-8111-111111111111", status: "active", scope: "vault", scopeId: null,
      term: "Release Gate", aliases: ["РГ"], definition: "Контрольная точка", origin: "owner_entry",
    }];
    await personalizationPage(main, new URLSearchParams("section=glossary"), async (path, payload) => {
      if (path === "planning-vault") return {name: "V", root: "/V", binding: "vault"};
      assert.equal(path, "glossary/view");
      const filtered = payload.scope === "direction";
      return {
        enabled: true, proposals: true, revision: "r1",
        counts: {active: 1, proposed: 0, archived: 0},
        directions: [{id: "it", title: "ИТ-проекты"}], projects: [], issues: [], legacyP5Count: 0,
        items: filtered ? [] : items, total: filtered ? 0 : 1, nextOffset: null,
      };
    });
    const scopeSel = main.querySelector('[name="glScope"]');
    scopeSel.value = "direction:it";
    scopeSel.dispatch("change");
    await new Promise(r => setTimeout(r, 0));
    assert.equal(main.querySelectorAll(".gl-table tbody tr").length, 0);
    const reset = main.querySelector(".gl-filters .text-link");
    assert.equal(reset.hidden, false);
    reset.click();
    await new Promise(r => setTimeout(r, 0));
    assert.equal(reset.hidden, true);
    assert.equal(main.querySelector(".gl-table tbody tr").dataset.glId, "11111111-1111-4111-8111-111111111111");
    assert.equal(main.querySelector(".pref-tabs [aria-current]").dataset.glTab, "active");
  } finally { cleanup(); }
});

test("paused glossary shows caution banner and disables proposal toggle without mutating state", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const main = doc.createElement("main");
    doc.body.append(main);
    await personalizationPage(main, new URLSearchParams("section=glossary"), async path => {
      if (path === "planning-vault") return {name: "V", root: "/V", binding: "vault"};
      assert.equal(path, "glossary/view");
      return {
        enabled: false, proposals: true, revision: "r1",
        counts: {active: 1, proposed: 0, archived: 0},
        directions: [], projects: [], issues: [], legacyP5Count: 2,
        items: [{
          id: "22222222-2222-4222-8222-222222222222", status: "active", scope: "vault", scopeId: null,
          term: "Iso E Super", aliases: ["изо е"], definition: "Древесный компонент.", origin: "owner_entry",
        }],
        total: 1, nextOffset: null,
      };
    });
    assert.match(main.textContent, /Словарь на паузе/);
    assert.match(main.textContent, /устаревшие файлы P5: 2/);
    assert.equal(main.querySelector("[data-gl-mode=enabled]").getAttribute("aria-checked"), "false");
    assert.ok(main.querySelector("[data-gl-mode=proposals]").disabled);
  } finally { cleanup(); }
});
