import assert from "node:assert/strict";
import test from "node:test";

import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {bindCaptureShortcut, captureURL, saveInboxText} from "../second_brain/web/intake/capture.js";
import {inboxNavigation, updateQuestionCount} from "../second_brain/web/intake/inbox-nav.js";
import {materialBrowser} from "../second_brain/web/intake/materials.js";
import {intakeViews} from "../second_brain/web/intake/intake.js";

test("the two capture forms validate UTF-8 bytes before sending and preserve source whitespace", async () => {
  const calls = [];
  const api = async (endpoint, data) => {
    calls.push({endpoint, data});
    return {path: "Inbox/Итоги встречи.md"};
  };
  await assert.rejects(saveInboxText(api, "  \n"), /Введите текст/);
  await assert.rejects(saveInboxText(api, "я".repeat(524289)), /1 МиБ/);
  assert.equal(calls.length, 0);
  const text = "  Следующая встреча\n";
  const saved = await saveInboxText(api, text, "  Итоги встречи  ");
  await saveInboxText(api, "строка", " ");
  assert.deepEqual(calls, [
    {endpoint: "inbox/text", data: {text, title: "Итоги встречи"}},
    {endpoint: "inbox/text", data: {text: "строка"}}
  ]);
  assert.equal(captureURL(saved), "#inbox?" + new URLSearchParams(saved));
  const old = {alreadyProcessed: true, revision: "a".repeat(64)};
  assert.equal(captureURL({...old, path: "Sources/Originals/test.txt"}), "/original/" + old.revision);
  assert.equal(captureURL({...old, path: "Sources/Originals/test.pdf"}), "/attachment/" + old.revision);
  assert.equal(captureURL({path: "Inbox/example.pdf"}), "");
});

test("capture shortcut submits intentional key presses, never IME, repeat, or pending writes", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const form = doc.createElement("form"), save = doc.createElement("button");
    form.append(save);
    bindCaptureShortcut(form, save);
    const sent = [];
    form.addEventListener("submit", event => sent.push(event.submitter));
    const enter = extra => form.trigger("keydown", {key: "Enter", ...extra});
    await enter({});
    await enter({ctrlKey: true, repeat: true});
    await enter({metaKey: true, isComposing: true});
    save.disabled = true;
    await enter({metaKey: true});
    assert.equal(sent.length, 0);
    save.disabled = false;
    await enter({ctrlKey: true});
    await enter({metaKey: true});
    assert.deepEqual(sent, [save, save]);
  } finally { cleanup(); }
});

test("inbox navigation distinguishes owner requests from technical checks and keeps capture focused", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc, {api: async () => ({items: []})});
    const nav = inboxNavigation(ui, "rules");
    assert.equal(nav.querySelector("[aria-current]").href, "#inbox?view=rules");
    updateQuestionCount(nav, ui, {triageOpen: 3, technicalOpen: 2});
    assert.match(nav.textAll(), /Вопросы владельцу · 3/);
    assert.match(nav.textAll(), /Технические проверки · 2/);
    updateQuestionCount(nav, ui, {});
    assert.doesNotMatch(nav.textAll(), /· 3|· 2/);
    const view = ui.node("div");
    doc.body.append(view);
    await intakeViews(ui).inbox(view, {params: new URLSearchParams("view=capture"), vault: "V", binding: "b1"});
    assert.equal(doc.activeElement, view.querySelector(".capture-form textarea"));
  } finally { cleanup(); }
});

test("material filters keep partially processed notes pending and update locally after a new capture", () => {
  const {doc, cleanup} = installDOM();
  try {
    const ui = makeUI(doc);
    const {panel, update} = materialBrowser(ui, "v1", () => {});
    doc.body.append(panel);
    const items = [
      {path: "Inbox/01 — Планёрка.txt", processed: true, remainingQueued: true},
      {path: "Inbox/02 — Поездка.md", processed: true},
      {path: "Inbox/03 — Пробная серия.md"},
      {path: "Inbox/04 — Приложение.jpg", attachment: true}
    ];
    update(items);
    const rows = () => panel.querySelectorAll(".inbox-material");
    const [all, pending, reviewed, attachments] = panel.querySelectorAll(".material-filter");
    pending.click();
    assert.equal(rows().length, 3);
    const query = panel.querySelector("input");
    query.value = "ПЛАНЕРКА";
    query.dispatch("input");
    assert.equal(rows().length, 1);
    assert.equal(rows()[0].href, "#inbox?" + new URLSearchParams({path: items[0].path}));
    update([...items, {path: "Inbox/Вторая планёрка.md"}]);
    assert.equal(rows().length, 2);
    reviewed.click();
    assert.equal(rows().length, 0);
    panel.querySelector(".material-empty button").click();
    assert.equal(query.value, "");
    assert.equal(all.getAttribute("aria-pressed"), "true");
    reviewed.click();
    assert.equal(rows().length, 1);
    assert.match(rows()[0].textAll(), /Поездка/);
    attachments.click();
    assert.equal(rows().length, 1);
    assert.ok(rows()[0].querySelector(".intake-action"));
    all.click();
    update(Array.from({length: 34}, (_, i) => ({path: "Inbox/" + i + ".md"})));
    assert.equal(rows().length, 30);
    panel.querySelector(".pager-more").click();
    assert.equal(rows().length, 34);
    assert.equal(panel.querySelector(".pager-more").hidden, true);
    assert.equal(doc.activeElement, rows()[30]);
  } finally { cleanup(); }
});

test("returning to Inbox restores the file search per vault without capturing a pasted image in search", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const ui = makeUI(doc, {api: async path => {
      calls.push(path);
      return {items: [{path:"Inbox/Личное.md"}, {path:"Inbox/Парфюмерия.md"}]};
    }});
    const views = intakeViews(ui);
    async function open(binding) {
      const view = ui.node("div");
      doc.body.replaceChildren(view);
      await views.inbox(view, {params: new URLSearchParams(), vault: "V", binding});
      return view.querySelector(".material-search input");
    }
    const search = await open("b1");
    search.value = "личное";
    search.dispatch("input");
    doc.dispatch("paste", {
      target: search,
      clipboardData: {getData: () => "", files: [{name:"private.png", type:"image/png", size:512}]}
    });
    assert.deepEqual(calls, ["inbox"]);
    assert.equal((await open("b2")).value, "");
    assert.equal((await open("b1")).value, "личное");
    assert.equal(doc.body.querySelectorAll(".inbox-material").length, 1);
  } finally { cleanup(); }
});

test("the personal team scope requires an explicit team and never substitutes unrelated people", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const apiCalls = [];
    const ui = makeUI(doc, {api: async path => {
      apiCalls.push(path);
      if (path.startsWith("org/tree")) return {totalUnits: 1, roots: [{id: "t1", name: "Команда запуска"}]};
      if (path.startsWith("people/context")) return {team: null, owner: null, revision: "r1"};
      return {items: [], total: 0};
    }});
    const view = ui.node("div");
    doc.body.append(view);
    await intakeViews(ui).people(view, {params: new URLSearchParams("scope=mine"), vault: "V", directions: []});
    assert.ok(view.querySelector(".directory-content").textAll().includes("Команда не выбрана."));
    assert.ok(!apiCalls.some(path => path.startsWith("people?")));
    const tree = view.querySelector(".org-tree-panel");
    assert.equal(tree.querySelector(".org-tree"), null);
    assert.ok(!apiCalls.some(path => path.startsWith("org/tree")));
    tree.open = true;
    await tree.trigger("toggle");
    assert.match(tree.querySelector(".org-tree").textAll(), /Команда запуска/);
  } finally { cleanup(); }
});
