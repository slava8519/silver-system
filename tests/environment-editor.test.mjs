import test from "node:test";
import assert from "node:assert/strict";
import {installDOM} from "./helpers/dom-fake.mjs";
import {editPage} from "../second_brain/web/app/record-editor.js";
import {editorDialogOpen, leaveEditor} from "../second_brain/web/shared/editor-dialog.js";
import {noteTemplate, noteSections, mergeNoteSections, noteLink, analysisReference} from "../second_brain/web/environments/editor-markdown.js";
import {noteEditor} from "../second_brain/web/environments/editor.js";
import {sourcePicker} from "../second_brain/web/environments/editor-sources.js";

const project = {id:"p1", title:"Маяк", path:"Projects/Маяк.md", type:"project", direction:"it"};
const env = {id:"e1", title:"Shop", type:"note", path:"Notes/Shop.md", aliases:["Shop", "environment/v1"], direction:"it"};
const catalog = [
  env, project, {...project, id:"p2", path:"Projects/Other (2).md", title:"Другой [2]"},
  {type:"direction", id:"it", title:"ИТ"},
  {type:"note", id:"n", title:"Письмо", path:"Notes/P #1.md"},
  {type:"note", id:"n2", title:"Письмо", path:"Notes/P #2.md"}
];
const oldBody = "## Назначение\nWhat?\n\n## Границы\nUTC\n\n## Источники\n- лог  \n\n\n" +
  "## Сопоставление\nID\n\n## Связи и проверка\nПроект «Маяк» [Маяк](../Projects/Mayak.md), ID p1.\nМоя запись.\n";

function install(t) {
  const {doc, cleanup} = installDOM();
  t.after(() => {
    if (editorDialogOpen()) {
      leaveEditor(() => {});
      doc.querySelector(".editor-discard .button-secondary")?.click();
    }
    cleanup();
  });
  const main = doc.createElement("main");
  doc.body.append(main);
  return {doc, main};
}

async function start(t, {record, kind, query, save}) {
  const {doc, main} = install(t);
  const navigated = [];
  const ctx = {
    getPageVersion: () => 1,
    async api(route, payload) {
      if (route === "workspace") return {records:catalog};
      if (route === "workspace/context?directions=1") return {name:"Test", directions:[catalog[3]]};
      if (route.startsWith("record?")) return record();
      assert.equal(route, record ? "records/edit" : "records/create");
      return save(payload);
    },
    go: hash => navigated.push(hash), refreshAfterEdit: saved => navigated.push(saved.revision)
  };
  await editPage(main, ctx, record ? "e1" : null, kind, new URLSearchParams(query), 1);
  const form = doc.querySelector("form");
  const input = (name, value) => {
    const field = form.querySelector('[name="' + name + '"]');
    assert.ok(field, "Field " + name);
    if (value !== undefined) { field.value = value; field.dispatch("input"); }
    return field;
  };
  return {form, input, navigated};
}

test("structured note edits preserve headings, language, whitespace and optional object section", () => {
  const sections = noteSections(oldBody, false);
  assert.equal(sections.update({purpose:"When?"}), oldBody.replace("What?", "When?"));
  assert.equal(sections.update({objects:""}), oldBody);
  assert.equal(sections.update({objects:"F03"}), oldBody.replace("## Источники", "## Объекты\nF03\n\n## Источники"));
  for (const analysis of [true, false]) {
    const original = noteTemplate(analysis, true);
    const key = analysis ? "question" : "purpose";
    const text = noteSections(original, analysis).update({[key]:"Вопрос"});
    assert.equal(text, original.replace("\n\n", "\nВопрос\n\n"));
    assert.equal(noteSections(text, analysis).get(key), "Вопрос");
    assert.equal(noteSections(text, analysis).update({[key]:""}), original);
    assert.equal(noteSections(text + "\n## Extra\nHandwritten", analysis), null);
  }
  for (const body of [oldBody + "## Назначение\nDuplicate", oldBody.replace("## Источники", "## Письма"),
    oldBody.replace("UTC", "~~~\n## Example\n~~~"), "<!-- example -->\n" + oldBody]) {
    assert.equal(noteSections(body, false), null);
  }
  assert.equal(noteLink("Notes/Nested/Shop.md", catalog[2]), "[Другой ［2］](../../Projects/Other%20%282%29.md)");
});

test("environment creation includes explicit projects, picked notes, profile key, stable create token and exact alias", async t => {
  const sent = [];
  const {form, input, navigated} = await start(t, {kind:"environment", query:"direction=it&project=p1",
    save(payload) {
      sent.push(payload);
      if (sent.length === 1) throw Error("offline");
      return {id:"e2"};
    }
  });
  input("title", "Test");
  input("aliases", "Alt\nenvironment/v1");
  input("purpose", "Why?");
  input("scope", "UTC");
  input("objects", "R7");
  input("matching", "ID");
  input("document", "n");
  input("document").closest(".env-editor-pick").querySelector("button").click();
  input("project", "p2");
  input("project").closest(".env-editor-pick").querySelector("button").click();
  form.querySelector(".env-editor-sources > button").click();
  input("sourceName", "Logs");
  input("sourceKey", "logs-lab");
  input("sourceData", "Requests");
  const markdown = input("body").value;
  assert.ok(markdown.includes("- [Письмо](P%20%231.md)"));
  assert.ok(markdown.includes("- mcp: logs-lab — Logs · Requests"));
  assert.match(markdown, /- project: p1 \[Маяк\]/);
  assert.match(markdown, /- project: p2 \[Другой ［2］\]/);
  const modes = form.querySelectorAll(".env-editor-modes button");
  modes[1].click();
  assert.equal(form.querySelector(".markdown-editor").hidden, false);
  modes[0].click();
  assert.equal(input("body").value, markdown);
  await form.trigger("submit");
  await form.trigger("submit");
  assert.equal(sent[0].requestId, sent[1].requestId);
  assert.deepEqual(sent[0].aliases, ["environment/v1", "Alt"]);
  assert.equal(sent[0].type, "note");
  assert.equal(sent[0].direction, "it");
  assert.equal(sent[0].body, markdown);
  assert.deepEqual(navigated, ["#record/e2"]);
});

test("analysis uses only the selected environment ID and keeps explicit evidence", async t => {
  let payload;
  const {form, input} = await start(t, {kind:"analysis", query:"environment=e1",
    save(values) { payload = values; return {id:"a1"}; }
  });
  input("title", "Check");
  input("question", "Когда?");
  input("conclusion", "+1 час");
  input("evidence", "R7, TR42");
  input("limitations", "No live data");
  input("next", "Confirm");
  await form.trigger("submit");
  assert.deepEqual(payload.aliases, ["analysis/v1"]);
  assert.equal(payload.direction, "it");
  const parts = noteSections(payload.body, true);
  assert.equal(parts.get("links"), "- environment: e1 [Shop](Shop.md)");
  assert.equal(parts.get("evidence"), "R7, TR42");
  assert.equal(parts.get("next"), "Confirm");
  const api = async () => ({records:catalog});
  await assert.rejects(noteEditor(api, null, "analysis", new URLSearchParams("environment=n")));
  assert.equal(await noteEditor(api, {...env, aliases:["environment/v10"]}, null), null);
  assert.equal(await noteEditor(api, {...env, aliases:["environment/v1", "analysis/v1"]}, null), null);
});

test("custom analysis Markdown keeps one visible relationship independent of comments and examples", () => {
  const body = "## My own heading\n~~~\n## Links\n- environment: example\n~~~\n\n## Связи\n" +
    "<!-- - environment: hidden -->\n- environment: e1 [Shop](Shop.md)\n";
  assert.equal(analysisReference(body), "e1");
  assert.equal(analysisReference(body + "- environment: e2\n"), null);
  assert.equal(analysisReference(body + "## Links\n- environment: e1\n"), null);
  assert.equal(analysisReference(body.replace("[Shop](Shop.md)", "bad link")), null);
});

test("analysis links ignore hidden Obsidian comments and match headings regardless of case", () => {
  const hidden = "%%\n## Links\n- environment: intended\n%%";
  assert.equal(analysisReference(hidden + "\n## links\n- environment: other"), "other");
  assert.equal(analysisReference("## Links\n%%\n- environment: intended\n%%"), null);
  assert.equal(analysisReference("## LINKS\n- environment: one\n## связи\n- environment: two"), null);
  assert.equal(analysisReference("## СвЯзИ\n%%hidden%%- environment: chosen %%note%%"), "chosen");
  assert.equal(analysisReference("## links\n%%\n<!--\n- environment: hidden\n%%\n- environment: visible"), "visible");
  assert.equal(analysisReference("<!--\n%%\n-->\n## links\n- environment: visible"), "visible");
  for (const literal of ["~~~\n%%\n~~~", "`%%`", "\\%%", "\\<!--"]) {
    assert.equal(analysisReference(literal + "\n## links\n- environment: visible"), "visible");
  }
  const original = noteTemplate(true, true, "- environment: chosen").replace("## Question", "## QUESTION")
    .replace("## Links", "## links");
  assert.equal(noteSections(original, true).update({question:"Why?"}), original.replace("QUESTION", "QUESTION\nWhy?"));
  const custom = original.replace("- environment: chosen", "%%\n- environment: chosen\n%%");
  assert.equal(noteSections(custom, true), null);
  assert.equal(mergeNoteSections(original, original.replace("QUESTION", "QUESTION\nNew"), custom, true), null);
});

test("a hidden selection cannot save a new analysis against another environment", async t => {
  const saved = [];
  const {form, input} = await start(t, {kind:"analysis", query:"environment=e1",
    save(payload) { saved.push(payload); return {id:"a1"}; }});
  input("title", "Test");
  form.querySelectorAll(".env-editor-modes button")[1].click();
  for (const body of ["%%\n## Links\n- environment: e1\n%%\n## links\n- environment: other",
    "## Links\n%%\n- environment: e1\n%%"]) {
    input("body", body);
    await form.trigger("submit");
    assert.equal(input("body").value, body);
    assert.equal(saved.length, 0);
    assert.ok(form.querySelector(".editor-feedback .field-error"));
  }
  const corrected = "%%\n## Links\n- environment: other\n%%\n## links\n- environment: e1";
  input("body", corrected);
  await form.trigger("submit");
  assert.equal(saved[0].body, corrected);
});

test("revision conflict compares files, preserves new sections and applies independent edits only after review", async t => {
  let file = {...env, body:oldBody, revision:"r1"};
  const sent = [];
  const {form, input, navigated} = await start(t, {record:() => file, save(values) {
    sent.push(values);
    if (sent.length === 1) {
      file = {...file, revision:"r2", body:oldBody.replace("UTC", "UTC+3") + "\n## Из Obsidian\nСохранить\n"};
      throw Object.assign(Error("changed"), {status:409});
    }
    return {revision:"r3"};
  }});
  assert.equal(input("aliases").value, "Shop");
  input("purpose", "Where?");
  input("aliases", "Shop\nСверка");
  await form.trigger("submit");
  assert.equal(form.querySelector('[type="submit"]').disabled, true);
  assert.ok(form.querySelector(".editor-differences").textAll().includes("Из Obsidian"));
  form.querySelector(".editor-feedback button").click();
  assert.equal(input("body").value, file.body.replace("What?", "Where?"));
  assert.equal(form.querySelector(".markdown-editor").hidden, false);
  await form.trigger("submit");
  assert.deepEqual(sent.map(row => row.revision), ["r1", "r2"]);
  assert.equal(sent[1].body, file.body.replace("What?", "Where?"));
  assert.deepEqual(sent[1].aliases, ["environment/v1", "Shop", "Сверка"]);
  assert.deepEqual(navigated, ["r3"]);
});

test("overlapping edits keep both texts for manual review and updates to custom notes omit an unchanged body", async t => {
  const original = oldBody + "\n## Notes\nOriginal";
  const draft = oldBody + "\n## Notes\nMine";
  const external = oldBody + "\n## Notes\nTheirs";
  assert.equal(mergeNoteSections(original, draft, external, false), null);
  let file = {...env, body:original, revision:"r1"};
  const sent = [];
  const {form, input} = await start(t, {record:() => file, save(values) {
    sent.push(values);
    if (sent.length === 1) {
      file = {...file, revision:"r2", body:external};
      throw Object.assign(Error("changed"), {status:409});
    }
    return {revision:"r3"};
  }});
  assert.equal(form.querySelector(".markdown-editor").hidden, false);
  input("body", draft);
  await form.trigger("submit");
  form.querySelector(".editor-feedback button").click();
  assert.equal(input("body").value, draft);
  assert.ok(form.querySelector(".editor-differences").textAll().includes("Theirs"));
  input("body", external);
  input("title", "New title");
  await form.trigger("submit");
  assert.deepEqual(sent[1], {id:"e1", revision:"r2", title:"New title"});
});

test("removing one canonical project reference keeps manual links and descriptions", t => {
  const {doc} = install(t);
  const text = doc.createElement("textarea");
  text.value = "Письмо [x](a.md)\n- project: p1 [Маяк](../Projects/Mayak.md)\nУточнение.";
  let latest;
  const picker = sourcePicker({key:"verification", text, path:env.path, catalog, change:v => { latest = v; }});
  picker.querySelector(".env-editor-item button").click();
  assert.equal(latest, "Письмо [x](a.md)\nУточнение.");
});

test("analysis line picker waits for confirmation, binds the revision and rejects stale or invalid selections", async t => {
  const {doc} = install(t);
  const text = doc.createElement("textarea");
  const source = {...catalog[4], raw:"First\r\nR7 TR42\r\nThird\r\n", revision:"b".repeat(64)};
  let release;
  const calls = [];
  const picker = sourcePicker({key:"evidence", text, path:"Notes/Result.md", catalog, change:()=>{},
    api(route) {
      calls.push(route);
      return new Promise(resolve => { release = resolve; });
    }});
  doc.body.append(picker);
  const select = picker.querySelector("[name=document]");
  const number = picker.querySelector("[name=evidenceLine]");
  const trigger = picker.querySelector(".env-editor-pick > button");
  const preview = picker.querySelector(".env-editor-line");
  const set = (field, value) => { field.value = value; field.dispatch("input"); };
  set(select, "n");
  set(number, "0");
  await trigger.trigger("click");
  assert.ok(preview.querySelector(".field-error"));
  assert.equal(calls.length, 0);
  set(number, "2");
  const pending = trigger.trigger("click");
  set(select, "n2");
  assert.equal(number.value, "");
  release(source);
  await pending;
  assert.equal(preview.textAll(), "");
  set(select, "n");
  set(number, "4");
  const outOfBounds = trigger.trigger("click");
  release(source);
  await outOfBounds;
  assert.ok(preview.querySelector(".field-error"));
  set(number, "2");
  const read = trigger.trigger("click");
  release(source);
  await read;
  assert.match(preview.textAll(), /R7 TR42/);
  const staleButton = preview.querySelector("button");
  set(number, "3");
  staleButton.click();
  assert.equal(text.value, "");
  const chosen = trigger.trigger("click");
  release(source);
  await chosen;
  assert.equal(text.value, "");
  preview.querySelector("button").click();
  assert.equal(text.value, "- [Письмо](P%20%231.md#L3@" + source.revision + ")");
  set(select, "n");
  set(number, "1");
  const last = trigger.trigger("click");
  picker.remove();
  release(source);
  await last;
  assert.equal(preview.querySelector("button"), null);
  assert.deepEqual(calls, Array(5).fill("record?id=n"));
});
