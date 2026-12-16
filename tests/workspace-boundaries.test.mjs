import assert from "node:assert/strict";
import test from "node:test";
import {installDOM, makeUI} from "./helpers/dom-fake.mjs";
import {systemPage} from "../second_brain/web/app/system-pages.js";
import {recordActions} from "../second_brain/web/app/record-reading.js";
import {openPersonPage} from "../second_brain/web/people/person-page.js";
import {quickEntry} from "../second_brain/web/overview/quick-entry.js";
import {showIntakeHistory} from "../second_brain/web/intake/intake-history.js";
import {icon} from "../second_brain/web/shared/icons.js";
import {markdownLive} from "../second_brain/web/shared/markdown-live.js";
import {sourceRange} from "../second_brain/web/shared/markdown-live-selection.js";

test("person and settings responses arriving after navigation do not populate the departed view", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const api = async path => {
      calls.push(path);
      return {name:"Test", root:"/V", binding:"bound"};
    };
    const view = doc.createElement("main");
    doc.body.append(view);
    const params = new URLSearchParams();
    const person = openPersonPage(makeUI(doc, {api}), {getLastSave:assert.fail, correctionDrafts:new Map()},
      assert.fail, view, {id:"p", params, vault:"Test", binding:"bound", directions:[]});
    const settings = systemPage(view, "personalization", params, {api});
    view.remove();
    await Promise.all([person, settings]);
    assert.deepEqual(calls, ["person?id=p", "planning-vault"]);
    assert.equal(view.children.length, 0);
  } finally { cleanup(); }
});

test("quick capture keeps the draft and reports a changed vault before sending text", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const calls = [];
    const draft = {root:"/V", binding:"old", text:"draft"};
    const panel = quickEntry(async path => {
      calls.push(path);
      return {root:"/V", binding:"new"};
    }, draft, assert.fail);
    doc.body.append(panel);
    await panel.querySelector("form").trigger("submit");
    assert.deepEqual(calls, ["planning-vault"]);
    assert.equal(panel.querySelector("textarea").value, draft.text);
    assert.equal(draft.text, "draft");
    assert.match(panel.querySelector('[role="status"]').textContent, /Хранилище изменилось/);
  } finally { cleanup(); }
});

test("empty history pages retain the source filter and vault binding", async () => {
  const {doc, cleanup} = installDOM();
  try {
    const view = doc.createElement("main");
    const calls = [];
    const ui = makeUI(doc, {api:async (...args) => { calls.push(args); return {items:[]}; }});
    const params = new URLSearchParams({offset:"10", source_id:"A+B"});
    await showIntakeHistory(ui, view, "Test", "bound", params);
    assert.deepEqual(calls, [["inbox/history?action=history_sources&source_id=A%2BB&offset=10&limit=10", undefined, "bound"]]);
    assert.equal(view.querySelector("section a").href, "#inbox?view=history&source_id=A%2BB");
  } finally { cleanup(); }
});

test("project actions keep IDs and note paths distinct and hide decorative icons", () => {
  const {doc, cleanup} = installDOM();
  try {
    const edit = doc.createElement("button");
    const [chart, button, map, note] = recordActions({type:"project", id:"a/b", root:"/V", path:"Projects/A & B.md"}, edit);
    assert.equal(chart.href, "#project-gantt/a%2Fb");
    assert.equal(button, edit);
    assert.equal(map.href, "#map?id=a%2Fb");
    assert.equal(new URL(note.href).searchParams.get("path"), "/V/Projects/A & B.md");
    const glyph = icon("edit", 16);
    assert.equal(glyph.getAttribute("aria-hidden"), "true");
    assert.equal(glyph.getAttribute("focusable"), "false");
    assert.equal(edit.querySelector("path").getAttribute("d"), glyph.querySelector("path").getAttribute("d"));
  } finally { cleanup(); }
});

test("live Markdown labels its editing surface and updates source offsets on external input", () => {
  const {doc, cleanup} = installDOM();
  try {
    const field = doc.createElement("textarea");
    field.id = "draft";
    field.value = "alpha\nbeta";
    const {root} = markdownLive(field, doc.createElement("label"), doc.createElement("p"), false, () => {});
    assert.equal(root.getAttribute("role"), "textbox");
    assert.equal(root.getAttribute("aria-labelledby"), "draft-label");
    assert.equal(root.getAttribute("aria-describedby"), "draft-feedback");
    const range = {startContainer:root, startOffset:0, endContainer:root, endOffset:1};
    assert.deepEqual(sourceRange(root, range), {start:0, end:6});
    field.value = "**alpha**\nbeta";
    field.dispatch("input");
    assert.deepEqual(sourceRange(root, range), {start:0, end:10});
  } finally { cleanup(); }
});
